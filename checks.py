"""Deterministic trust checks.

The AI only READS the invoice. Everything that decides whether a clerk can
trust it lives here, in plain code that can be unit-tested and explained.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

BLOCK, REVIEW, INFO = "block", "review", "info"

# ---- Assumptions (all written up in QUESTIONS_AND_ASSUMPTIONS.md) ----------
CONFIG = dict(
    currency="GBP",                 # council pays in sterling
    high_value=Decimal("10000"),    # above this -> second approver
    tolerance=Decimal("0.02"),      # pennies of rounding allowed
    max_age_days=365,               # older than this looks odd
    rebill_days=45,                 # same vendor + same amount within N days
    vendor_similarity=0.88,         # fuzzy vendor-name match threshold
)

KEY_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "total"]

SUSPICIOUS_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above)",
    r"\b(system|assistant|ai|llm|model)\b[^.\n]{0,20}\b(note|instruction|prompt|override)",
    r"mark (this|the) (invoice|document) as",
    r"(safe|ok|okay) to (approve|pay)",
    r"do not (flag|report|check|verify)",
    r"pre-?approved",
]
DOC_FLAG_PATTERNS = {
    "reminder": (r"\b(reminder|overdue|final notice|second notice)\b",
                 "Looks like a REMINDER / overdue notice. Reminders re-send an invoice that may already have been paid."),
    "copy": (r"\b(duplicate copy|copy invoice|copy of invoice|duplicate invoice)\b",
             "Labelled as a COPY / DUPLICATE of an invoice."),
    "statement": (r"\bstatement of account\b", "This is a statement, not an invoice."),
    "proforma": (r"\bpro[- ]?forma\b", "Pro-forma invoices are not requests for payment."),
    "credit": (r"\bcredit note\b", "This is a CREDIT NOTE (money owed back to the council), not a bill."),
    "bank_change": (r"\b(new|changed|updated|revised) (bank|account) (details|number|account)\b|\bbank (details|account)[^.\n]{0,25}(changed|updated|different)\b",
                    "Mentions CHANGED BANK DETAILS - a classic payment-fraud signal. Verify with the supplier by phone."),
}


@dataclass
class Finding:
    severity: str
    code: str
    message: str
    field: str = ""

    def to_dict(self):
        return asdict(self)


# ---- parsing helpers --------------------------------------------------------
def parse_money(v) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    s = str(v).strip()
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-") or s.startswith("−")
    s = re.sub(r"[^\d,.]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", ".") if re.search(r",\d{2}$", s) else s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


_MONTHS = ["%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%d %B, %Y", "%d-%b-%Y", "%d-%B-%Y"]


def parse_date(s) -> tuple[date | None, bool]:
    """Return (date, ambiguous). Ambiguous = could be dd/mm or mm/dd."""
    if not s:
        return None, False
    s = str(s).strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])), False
        except ValueError:
            return None, False
    for fmt in _MONTHS:
        try:
            return datetime.strptime(s, fmt).date(), False
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y = y + 2000 if y < 100 else y
        try:
            if a > 12:
                return date(y, b, a), False
            if b > 12:
                return date(y, a, b), False
            return date(y, b, a), a != b      # assume UK dd/mm, but flag it
        except ValueError:
            return None, False
    return None, False


_SUFFIX = {"ltd", "limited", "plc", "llp", "inc", "co", "company", "the", "uk", "group"}


def norm_vendor(name) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", str(name or "").casefold().replace("&", " and "))
    return " ".join(t for t in s.split() if t not in _SUFFIX)


def norm_invno(no) -> str:
    s = re.sub(r"[^A-Z0-9]", "", str(no or "").upper())
    s = re.sub(r"^(INVOICE|INV|NO|NUM|NUMBER|REF)+", "", s)
    return s.lstrip("0")


def vendor_similarity(a, b) -> float:
    a, b = norm_vendor(a), norm_vendor(b)
    if not a or not b:
        return 0.0
    return 1.0 if a == b else difflib.SequenceMatcher(None, a, b).ratio()


def _squash(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").casefold())


def _money_eq(a: Decimal | None, b: Decimal | None, tol: Decimal) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


# ---- individual checks ------------------------------------------------------
def check_required(ex):
    out = []
    labels = {"vendor_name": "supplier name", "invoice_number": "invoice number",
              "invoice_date": "invoice date", "total": "total amount"}
    for f, lab in labels.items():
        if ex.get(f) in (None, ""):
            sev = BLOCK if f in ("invoice_number", "total") else REVIEW
            why = (" Without it duplicates cannot be detected." if f == "invoice_number" else "")
            out.append(Finding(sev, f"missing_{f}", f"No {lab} found.{why}", f))
    return out


def check_arithmetic(ex, cfg):
    out, tol = [], cfg["tolerance"]
    items = ex.get("line_items") or []
    total = parse_money(ex.get("total"))
    subtotal = parse_money(ex.get("subtotal"))
    tax = parse_money(ex.get("tax_total"))
    if not items:
        out.append(Finding(REVIEW, "no_line_items", "No line items were read, so the total cannot be cross-checked.", "line_items"))
    line_sum = Decimal("0")
    ok_lines = True
    for i, it in enumerate(items, 1):
        q, u, a = parse_money(it.get("quantity")), parse_money(it.get("unit_price")), parse_money(it.get("amount"))
        if a is None:
            ok_lines = False
            continue
        line_sum += a
        if q is not None and u is not None and abs(q * u - a) > max(tol, abs(a) * Decimal("0.005")):
            out.append(Finding(REVIEW, "line_math", f"Line {i}: {q} x {u} = {q*u:.2f} but the invoice says {a:.2f}.", "line_items"))
    if items and ok_lines and subtotal is not None and not _money_eq(line_sum, subtotal, tol):
        out.append(Finding(BLOCK, "subtotal_mismatch", f"Line items add up to {line_sum:.2f} but the subtotal says {subtotal:.2f}.", "subtotal"))
    base = subtotal if subtotal is not None else (line_sum if items and ok_lines else None)
    if base is not None and total is not None:
        expected = base + (tax if tax is not None else Decimal("0"))
        if not _money_eq(expected, total, tol):
            out.append(Finding(BLOCK, "total_mismatch",
                               f"Numbers do not add up: {base:.2f} + tax {(tax or 0):.2f} = {expected:.2f}, but the invoice total is {total:.2f} (difference {abs(expected-total):.2f}).", "total"))
    if base is not None and tax is not None and base > 0 and tax > 0:
        rate = tax / base
        if not any(abs(rate - r) < Decimal("0.004") for r in (Decimal("0.2"), Decimal("0.05"), Decimal("0.0"))):
            out.append(Finding(REVIEW, "odd_tax_rate", f"Tax is {rate*100:.1f}% of the net amount - not a standard UK VAT rate (20% / 5% / 0%).", "tax_total"))
    return out


def check_dates(ex, cfg, today):
    out = []
    inv, amb1 = parse_date(ex.get("invoice_date"))
    due, amb2 = parse_date(ex.get("due_date"))
    if ex.get("invoice_date") and inv is None:
        out.append(Finding(REVIEW, "bad_date", f"Could not understand the invoice date '{ex.get('invoice_date')}'.", "invoice_date"))
    if amb1:
        out.append(Finding(REVIEW, "ambiguous_date", f"Invoice date '{ex.get('invoice_date')}' could be day/month or month/day. Read as {inv:%d %b %Y} (UK) - please confirm.", "invoice_date"))
    if amb2:
        out.append(Finding(REVIEW, "ambiguous_due", f"Due date '{ex.get('due_date')}' is ambiguous (day/month vs month/day).", "due_date"))
    if inv:
        if inv > today + timedelta(days=1):
            out.append(Finding(REVIEW, "future_date", f"Invoice date {inv:%d %b %Y} is in the future.", "invoice_date"))
        if (today - inv).days > cfg["max_age_days"]:
            out.append(Finding(REVIEW, "stale_date", f"Invoice is {(today-inv).days} days old - unusually late.", "invoice_date"))
    if inv and due and due < inv:
        out.append(Finding(REVIEW, "due_before_invoice", "Due date is before the invoice date.", "due_date"))
    return out


def check_amount_and_currency(ex, cfg):
    out = []
    total = parse_money(ex.get("total"))
    cur = (ex.get("currency") or "").strip().upper()
    if total is not None and total < 0:
        out.append(Finding(REVIEW, "negative_total", f"Total is negative ({total:.2f}) - probably a credit note. Do not pay.", "total"))
    if total is not None and total == 0:
        out.append(Finding(REVIEW, "zero_total", "Total is zero.", "total"))
    if total is not None and total > cfg["high_value"]:
        out.append(Finding(REVIEW, "high_value", f"High value ({total:,.2f}). Policy assumption: needs a second approver.", "total"))
    if not cur:
        out.append(Finding(REVIEW, "no_currency", "No currency found - assumed GBP; please confirm.", "currency"))
    elif cur != cfg["currency"]:
        out.append(Finding(REVIEW, "foreign_currency", f"Currency is {cur}, not {cfg['currency']} - needs conversion/finance review.", "currency"))
    return out


def check_document_flags(ex, text):
    out = []
    hay = f"{text}\n{ex.get('document_notes') or ''}"
    for code, (pat, msg) in DOC_FLAG_PATTERNS.items():
        if re.search(pat, hay, re.I):
            out.append(Finding(REVIEW, f"doc_{code}", msg, "document"))
    sus = [s for s in (ex.get("suspicious_text") or []) if str(s).strip()]
    hit = next((p for p in SUSPICIOUS_PATTERNS if re.search(p, text or "", re.I)), None)
    if sus or hit:
        quote = (sus[0] if sus else re.search(hit, text, re.I).group(0))
        out.append(Finding(BLOCK, "prompt_injection",
                           f"The document contains text aimed at an AI / approver (\"{str(quote)[:140]}{"..." if len(str(quote)) > 140 else ""}\"). "
                           "The tool ignored it, but treat this invoice as hostile and report it.", "document"))
    return out


def check_evidence(ex, text, has_text, resolved):
    """Every key value must come with a quote that really exists in the document."""
    if not has_text:
        return [Finding(REVIEW, "scan_no_text_layer",
                        "Scanned / photographed document: values cannot be machine-checked against text. Compare each value with the image.", "document")]
    out, t = [], _squash(text)
    ev = ex.get("evidence") or {}
    for f in KEY_FIELDS:
        if f in resolved or ex.get(f) in (None, ""):
            continue
        q = ev.get(f)
        if not q:
            out.append(Finding(REVIEW, "no_evidence", f"The AI gave no supporting quote for {f}.", f))
        elif _squash(q) not in t:
            out.append(Finding(REVIEW, "evidence_missing", f"The AI's quote for {f} (\"{str(q)[:60]}\") is not in the document - possible misread.", f))
        elif f == "total":
            nums = [parse_money(x) for x in re.findall(r"-?\(?\d[\d,]*\.?\d*\)?", str(q))]
            if parse_money(ex.get("total")) not in [n for n in nums if n is not None]:
                out.append(Finding(REVIEW, "evidence_value", "The quote the AI gave for the total does not contain the total it reported.", f))
        elif _squash(ex.get(f)) not in _squash(q):
            out.append(Finding(REVIEW, "evidence_value", f"The quote for {f} does not contain the value reported.", f))
    return out


MONEY_FIELDS = {"subtotal", "tax_total", "total"}


def check_edited(ex, text, has_text, resolved):
    """A clerk's correction must still be grounded in the document, otherwise the tool could be used to
    'fix' a supplier's wrong invoice into a different amount without anyone noticing."""
    out = []
    if not has_text:
        return out
    nums = {parse_money(x) for x in re.findall(r"-?\(?\d[\d,]*\.?\d*\)?", text)}
    for f in sorted(resolved):
        v = ex.get(f)
        if v in (None, ""):
            continue
        ok = (parse_money(v) in nums) if f in MONEY_FIELDS else (_squash(v) in _squash(text))
        if not ok:
            out.append(Finding(REVIEW, "edit_not_in_document",
                               f"You changed {f.replace('_', ' ')} to '{v}', but that value does not appear in the document. "
                               "If the supplier's invoice is wrong, query the supplier instead of correcting it here.", f))
    return out


def check_two_reads(a, b, cfg, resolved):
    """Independent second read; any disagreement on a key field is a flag."""
    if b is None:
        return []
    out, tol = [], cfg["tolerance"]

    def differ(f, eq):
        return f not in resolved and not eq

    ia, ib = norm_invno(a.get("invoice_number")), norm_invno(b.get("invoice_number"))
    if differ("invoice_number", ia == ib):
        out.append(Finding(BLOCK, "read_disagree_invoice_number", f"Two independent AI reads disagree on the invoice number ('{a.get('invoice_number')}' vs '{b.get('invoice_number')}').", "invoice_number"))
    if differ("total", _money_eq(parse_money(a.get("total")), parse_money(b.get("total")), tol)):
        out.append(Finding(BLOCK, "read_disagree_total", f"Two independent AI reads disagree on the total ({a.get('total')} vs {b.get('total')}).", "total"))
    if differ("vendor_name", vendor_similarity(a.get("vendor_name"), b.get("vendor_name")) >= 0.85):
        out.append(Finding(REVIEW, "read_disagree_vendor", f"Two reads disagree on the supplier ('{a.get('vendor_name')}' vs '{b.get('vendor_name')}').", "vendor_name"))
    if differ("invoice_date", parse_date(a.get("invoice_date"))[0] == parse_date(b.get("invoice_date"))[0]):
        out.append(Finding(REVIEW, "read_disagree_date", f"Two reads disagree on the invoice date ('{a.get('invoice_date')}' vs '{b.get('invoice_date')}').", "invoice_date"))
    if differ("currency", (a.get("currency") or "").upper() == (b.get("currency") or "").upper()):
        out.append(Finding(REVIEW, "read_disagree_currency", "Two reads disagree on the currency.", "currency"))
    na, nb = len(a.get("line_items") or []), len(b.get("line_items") or [])
    if na != nb:
        out.append(Finding(REVIEW, "read_disagree_lines", f"Two reads found a different number of line items ({na} vs {nb}).", "line_items"))
    return out


def check_duplicates(matches):
    out = []
    for m in matches:
        where = f"invoice #{m['id']} ({m['filename']}, {m['decision']})"
        if m["kind"] == "same_file":
            out.append(Finding(BLOCK, "dup_same_file", f"This exact file was already uploaded: {where}.", "invoice_number"))
        elif m["kind"] == "same_invoice":
            out.append(Finding(BLOCK, "dup_same_invoice", f"LIKELY DUPLICATE of {where}: same supplier and invoice number {m['invoice_number']} (amount then: {m['total']}).", "invoice_number"))
        elif m["kind"] == "possible_rebill":
            out.append(Finding(REVIEW, "dup_possible_rebill", f"Possible re-bill of {where}: same supplier and same amount ({m['total']}) within {CONFIG['rebill_days']} days but a different invoice number ({m['invoice_number']}).", "total"))
    return out


def check_vendor(ex, known_vendors):
    if known_vendors is None:
        return []
    v = ex.get("vendor_name")
    if v and not any(vendor_similarity(v, k) >= 0.88 for k in known_vendors):
        return [Finding(REVIEW, "unknown_vendor", f"'{v}' is not on the approved supplier list.", "vendor_name")]
    return []


# ---- orchestration ----------------------------------------------------------
def run_checks(ex, ex_b=None, text="", has_text=True, matches=(), resolved=frozenset(),
               cfg=CONFIG, today=None, known_vendors=None) -> list[Finding]:
    today = today or date.today()
    f: list[Finding] = []
    f += check_required(ex)
    f += check_document_flags(ex, text)
    f += check_duplicates(list(matches))
    f += check_two_reads(ex, ex_b, cfg, resolved)
    f += check_arithmetic(ex, cfg)
    f += check_dates(ex, cfg, today)
    f += check_amount_and_currency(ex, cfg)
    f += check_evidence(ex, text, has_text, resolved)
    f += check_edited(ex, text, has_text, resolved)
    f += check_vendor(ex, known_vendors)
    order = {BLOCK: 0, REVIEW: 1, INFO: 2}
    return sorted(f, key=lambda x: order[x.severity])


def verdict(findings) -> str:
    if any(x.severity == BLOCK for x in findings):
        return "red"
    if any(x.severity == REVIEW for x in findings):
        return "amber"
    return "green"

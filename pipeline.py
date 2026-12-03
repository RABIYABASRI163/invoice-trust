"""upload -> read twice -> check -> ledger. Kept separate from Flask so it can be tested."""
import json
import os
import shutil
import uuid

from pypdf import PdfReader
from werkzeug.utils import secure_filename

import extractor
import ledger
from checks import parse_money, run_checks, verdict

UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "data", "uploads"))
EDITABLE = ["vendor_name", "invoice_number", "invoice_date", "due_date", "po_number", "currency", "subtotal", "tax_total", "total"]


def text_layer(path):
    """Text the PDF itself contains (not AI). Scans/photos have none."""
    if not path.lower().endswith(".pdf"):
        return "", False
    try:
        t = "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
    except Exception:
        return "", False
    return t, len(t.strip()) > 40


def process(src_path, filename):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    safe = secure_filename(filename) or "invoice"
    stored = os.path.join(UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}_{safe}")
    shutil.copy(src_path, stored)
    sha = extractor.sha256_of(stored)
    a, b, mode = extractor.extract(stored)
    text, has_text = text_layer(stored)
    with ledger.db() as c:
        matches = ledger.find_matches(c, a, sha)
        findings = run_checks(a, b, text, has_text, matches, known_vendors=ledger.known_vendors())
        status = verdict(findings)
        cur = c.execute(
            "INSERT INTO invoices(created, filename, stored_path, sha256, vendor, vendor_norm, invoice_number, invno_norm,"
            " total, currency, invoice_date, status, mode, text_layer, read_a, read_b, final_json, findings_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ledger.now(), safe, stored, sha, a.get("vendor_name"), "", a.get("invoice_number"), "",
             str(a.get("total") or ""), a.get("currency"), a.get("invoice_date"), status, mode, int(has_text),
             json.dumps(a), json.dumps(b), json.dumps(a), json.dumps([f.to_dict() for f in findings])))
        iid = cur.lastrowid
        _refresh_keys(c, iid, a)
        ledger.log(c, iid, "uploaded", f"mode={mode}; verdict={status}; {len(findings)} findings")
    return iid


def _refresh_keys(c, iid, ex):
    from checks import norm_invno, norm_vendor
    c.execute("UPDATE invoices SET vendor=?, vendor_norm=?, invoice_number=?, invno_norm=?, total=?, currency=?, invoice_date=? WHERE id=?",
              (ex.get("vendor_name"), norm_vendor(ex.get("vendor_name")), ex.get("invoice_number"),
               norm_invno(ex.get("invoice_number")), str(ex.get("total") or ""), ex.get("currency"), ex.get("invoice_date"), iid))


def recheck(c, row, edits):
    """Re-run every check on the clerk's (possibly corrected) values."""
    a, b = json.loads(row["read_a"]), json.loads(row["read_b"])
    final = json.loads(row["final_json"])
    changed = {}
    for k, v in edits.items():
        v = (v or "").strip()
        old = "" if final.get(k) is None else str(final.get(k))
        if k in EDITABLE and k in ("subtotal", "tax_total", "total"):
            same = parse_money(old) == parse_money(v)
        else:
            same = v == old
        if k in EDITABLE and not same:
            changed[k] = (old, v)
            final[k] = v if v != "" else None
    text, has_text = text_layer(row["stored_path"])
    matches = ledger.find_matches(c, final, row["sha256"], exclude_id=row["id"])
    findings = run_checks(final, b, text, has_text, matches, resolved=frozenset(changed), known_vendors=ledger.known_vendors())
    return final, findings, changed

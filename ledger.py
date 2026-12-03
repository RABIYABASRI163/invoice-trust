"""Tiny SQLite ledger: remembers every invoice seen so duplicates are caught."""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from checks import CONFIG, norm_invno, norm_vendor, parse_date, vendor_similarity

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(__file__), "data", "ledger.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, filename TEXT, stored_path TEXT, sha256 TEXT,
  vendor TEXT, vendor_norm TEXT, invoice_number TEXT, invno_norm TEXT, total TEXT, currency TEXT,
  invoice_date TEXT, status TEXT, decision TEXT DEFAULT 'pending', decision_note TEXT,
  mode TEXT, text_layer INTEGER, read_a TEXT, read_b TEXT, final_json TEXT, findings_json TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, ts TEXT, action TEXT, detail TEXT);
"""


def db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def log(c, invoice_id, action, detail=""):
    c.execute("INSERT INTO audit(invoice_id, ts, action, detail) VALUES (?,?,?,?)", (invoice_id, now(), action, detail))


def find_matches(c, ex, sha, exclude_id=None):
    """Compare against every earlier invoice that was not rejected."""
    rows = c.execute("SELECT * FROM invoices WHERE decision != 'rejected' AND id != ?", (exclude_id or -1,)).fetchall()
    inv_no = norm_invno(ex.get("invoice_number"))
    total = str(ex.get("total") or "").strip()
    d_new, _ = parse_date(ex.get("invoice_date"))
    out = []
    for r in rows:
        base = dict(id=r["id"], filename=r["filename"], decision=r["decision"],
                    invoice_number=r["invoice_number"], total=r["total"])
        if sha and r["sha256"] == sha:
            out.append({**base, "kind": "same_file"})
            continue
        sim = vendor_similarity(ex.get("vendor_name"), r["vendor"])
        same_vendor = sim >= CONFIG["vendor_similarity"]
        if inv_no and r["invno_norm"] == inv_no and same_vendor:
            out.append({**base, "kind": "same_invoice"})
            continue
        d_old, _ = parse_date(r["invoice_date"])
        if (same_vendor and total and r["total"] and _num(total) == _num(r["total"])
                and d_new and d_old and abs((d_new - d_old).days) <= CONFIG["rebill_days"]):
            out.append({**base, "kind": "possible_rebill"})
    return out


def _num(s):
    from checks import parse_money
    return parse_money(s)


def known_vendors():
    """Optional approved supplier list (data/vendors.json). None = not configured."""
    p = os.path.join(os.path.dirname(__file__), "data", "vendors.json")
    if os.path.exists(p):
        return json.load(open(p))
    return None

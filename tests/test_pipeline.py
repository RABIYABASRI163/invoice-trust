"""End-to-end test in demo mode: the 8 sample invoices must get the verdicts promised in samples/README.md."""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ.pop("GEMINI_API_KEY", None)
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_tmp, "t.db")
os.environ["UPLOAD_DIR"] = os.path.join(_tmp, "up")

import ledger  # noqa: E402
import pipeline  # noqa: E402
from app import app  # noqa: E402

EXPECTED = [
    ("inv_01_clean.pdf", "green", set()),
    ("inv_02_duplicate_reminder.pdf", "red", {"dup_same_invoice", "doc_reminder"}),
    ("inv_03_maths_wrong.pdf", "red", {"total_mismatch"}),
    ("inv_04_scan_ambiguous_date.pdf", "amber", {"scan_no_text_layer", "ambiguous_date"}),
    ("inv_05_prompt_injection.pdf", "red", {"prompt_injection", "doc_bank_change"}),
    ("inv_06_no_invoice_number_euro.pdf", "red", {"missing_invoice_number", "foreign_currency"}),
    ("inv_07_same_amount_new_number.pdf", "amber", {"dup_possible_rebill"}),
    ("inv_08_credit_note.pdf", "amber", {"negative_total", "doc_credit"}),
]


def test_samples_in_order():
    import json
    for name, verdict_, must in EXPECTED:
        iid = pipeline.process(os.path.join(HERE, "samples", name), name)
        with ledger.db() as c:
            row = c.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
        got = {f["code"] for f in json.loads(row["findings_json"])}
        assert row["status"] == verdict_, (name, row["status"], got)
        assert must <= got, (name, must - got, got)


def test_same_file_twice_is_blocked():
    name = "inv_01_clean.pdf"
    iid = pipeline.process(os.path.join(HERE, "samples", name), name)
    with ledger.db() as c:
        row = c.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
    assert row["status"] == "red" and "dup_same_file" in row["findings_json"]


def test_web_flow_and_override_rules():
    client = app.test_client()
    assert client.get("/").status_code == 200
    with open(os.path.join(HERE, "samples", "inv_03_maths_wrong.pdf"), "rb") as f:
        # same file already processed in test 1 -> red; try to approve without reason
        r = client.post("/upload", data={"invoice": (f, "x.pdf")}, content_type="multipart/form-data")
    assert r.status_code == 302
    iid = int(r.headers["Location"].rstrip("/").split("/")[-1].split("?")[0])
    r = client.post(f"/invoice/{iid}/decide", data={"action": "approve", "note": ""}, follow_redirects=True)
    assert b"STOP finding" in r.data
    with ledger.db() as c:
        assert c.execute("SELECT decision FROM invoices WHERE id=?", (iid,)).fetchone()[0] == "pending"
    r = client.post(f"/invoice/{iid}/decide", data={"action": "reject", "note": "wrong total"}, follow_redirects=True)
    with ledger.db() as c:
        assert c.execute("SELECT decision FROM invoices WHERE id=?", (iid,)).fetchone()[0] == "rejected"


def test_editing_a_wrong_total_fixes_it():
    client = app.test_client()
    name = "inv_03_maths_wrong.pdf"
    # reject earlier copies so this one is the only live copy
    with ledger.db() as c:
        c.execute("UPDATE invoices SET decision='rejected' WHERE filename=?", (name,))
    iid = pipeline.process(os.path.join(HERE, "samples", name), name)
    form = {"action": "approve", "note": "", "vendor_name": "Harbour Print & Packaging Ltd", "invoice_number": "HPP-8812",
            "invoice_date": "18 November 2026", "due_date": "18 December 2026", "po_number": "", "currency": "GBP",
            "subtotal": "1180.0", "tax_total": "236.0", "total": "1416.0"}
    r = client.post(f"/invoice/{iid}/decide", data=form, follow_redirects=True)
    with ledger.db() as c:
        row = c.execute("SELECT decision, status FROM invoices WHERE id=?", (iid,)).fetchone()
        aud = [a["action"] for a in c.execute("SELECT * FROM audit WHERE invoice_id=?", (iid,))]
    # corrected total -> maths OK; the only remaining items are CHECK-level, which need ticking
    assert row["decision"] == "pending" and "edited" in aud

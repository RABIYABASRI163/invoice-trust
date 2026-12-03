import json
import os

from flask import Flask, abort, redirect, render_template, request, send_file, url_for

import ledger
import pipeline
from checks import BLOCK, REVIEW, Finding, verdict
from extractor import ExtractionError

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
ALLOWED = {"pdf", "png", "jpg", "jpeg"}

VERDICT_TEXT = {
    "green": ("Safe to approve", "All checks passed. A quick glance is still enough."),
    "amber": ("Needs a human look", "Tick each item below once you have checked it, then approve."),
    "red": ("Do not pay yet", "A serious problem was found. Resolve it, query the supplier, or reject."),
}


@app.template_filter("money")
def money(v):
    from checks import parse_money
    d = parse_money(v)
    return "" if v in (None, "") else (f"{d:.2f}" if d is not None else str(v))


@app.template_filter("fromjson")
def fromjson(s):
    return json.loads(s) if s else None


@app.route("/")
def index():
    with ledger.db() as c:
        rows = c.execute("SELECT * FROM invoices ORDER BY id DESC LIMIT 50").fetchall()
    demo = not os.environ.get("GEMINI_API_KEY")
    return render_template("index.html", rows=rows, demo=demo, error=request.args.get("error"))


@app.route("/upload", methods=["POST"])
def upload():
    f = request.files.get("invoice")
    if not f or not f.filename:
        return redirect(url_for("index", error="Choose a file first."))
    if f.filename.rsplit(".", 1)[-1].lower() not in ALLOWED:
        return redirect(url_for("index", error="Only PDF, PNG or JPG files are accepted."))
    tmp = os.path.join(pipeline.UPLOAD_DIR, "_incoming")
    os.makedirs(pipeline.UPLOAD_DIR, exist_ok=True)
    f.save(tmp)
    try:
        iid = pipeline.process(tmp, f.filename)
    except ExtractionError as e:
        return redirect(url_for("index", error=str(e)))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return redirect(url_for("invoice", iid=iid))


def _load(c, iid):
    row = c.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
    if not row:
        abort(404)
    return row


@app.route("/invoice/<int:iid>")
def invoice(iid):
    with ledger.db() as c:
        row = _load(c, iid)
        audit = c.execute("SELECT * FROM audit WHERE invoice_id=? ORDER BY id", (iid,)).fetchall()
    findings = json.loads(row["findings_json"])
    final = json.loads(row["final_json"])
    flagged = {f["field"] for f in findings if f["severity"] in (BLOCK, REVIEW)}
    title, sub = VERDICT_TEXT[row["status"]]
    return render_template("invoice.html", r=row, ex=final, findings=findings, flagged=flagged,
                           title=title, sub=sub, audit=audit, editable=pipeline.EDITABLE,
                           is_image=not row["stored_path"].lower().endswith(".pdf"))


@app.route("/file/<int:iid>")
def file(iid):
    with ledger.db() as c:
        row = _load(c, iid)
    return send_file(row["stored_path"])


@app.route("/invoice/<int:iid>/decide", methods=["POST"])
def decide(iid):
    action = request.form.get("action")
    with ledger.db() as c:
        row = _load(c, iid)
        if row["decision"] not in ("pending", "query"):
            return redirect(url_for("invoice", iid=iid))
        edits = {k: request.form.get(k, "") for k in pipeline.EDITABLE}
        final, findings, changed = pipeline.recheck(c, row, edits)
        status = verdict(findings)
        note = (request.form.get("note") or "").strip()
        problems = []

        if action == "approve":
            need = [f for f in findings if f.severity == REVIEW]
            ticked = set(request.form.getlist("ack"))
            if status == "red":
                if len(note) < 10 or not request.form.get("override_confirm"):
                    problems.append("This invoice has a STOP finding. To approve anyway you must tick the confirmation and write a reason (10+ characters).")
            elif any(f.code + "|" + f.field not in ticked for f in need):
                problems.append("Tick every flagged item to confirm you have checked it.")
            if not problems:
                decision = "approved_override" if status == "red" else "approved"
                _finish(c, row, final, findings, changed, decision, note)
                return redirect(url_for("invoice", iid=iid))
        elif action in ("reject", "query"):
            if len(note) < 5:
                problems.append("Please write a short reason.")
            else:
                _finish(c, row, final, findings, changed, "rejected" if action == "reject" else "query", note)
                return redirect(url_for("invoice", iid=iid))
        # not allowed: show the page again with the re-checked result (nothing saved except the new verdict)
        c.execute("UPDATE invoices SET final_json=?, findings_json=?, status=? WHERE id=?",
                  (json.dumps(final), json.dumps([f.to_dict() for f in findings]), status, iid))
        pipeline._refresh_keys(c, iid, final)
        if changed:
            ledger.log(c, iid, "edited", "; ".join(f"{k}: '{o}' -> '{n}'" for k, (o, n) in changed.items()))
    return redirect(url_for("invoice", iid=iid, msg=" ".join(problems) or "Updated."))


def _finish(c, row, final, findings, changed, decision, note):
    if changed:
        ledger.log(c, row["id"], "edited", "; ".join(f"{k}: '{o}' -> '{n}'" for k, (o, n) in changed.items()))
    c.execute("UPDATE invoices SET final_json=?, findings_json=?, status=?, decision=?, decision_note=? WHERE id=?",
              (json.dumps(final), json.dumps([f.to_dict() for f in findings]), verdict(findings), decision, note, row["id"]))
    pipeline._refresh_keys(c, row["id"], final)
    ledger.log(c, row["id"], decision, note)


@app.route("/audit")
def audit():
    with ledger.db() as c:
        rows = c.execute("SELECT a.*, i.filename FROM audit a LEFT JOIN invoices i ON i.id=a.invoice_id ORDER BY a.id DESC LIMIT 200").fetchall()
    return render_template("audit.html", rows=rows)


@app.route("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))

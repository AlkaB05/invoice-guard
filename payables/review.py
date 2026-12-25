"""What people decide: approvals, confirmed item names, and the log of both."""
import hashlib

from .match import run_checks
from .resolve import is_specific, normal


class ReviewError(ValueError):
    pass


def findings_for(db, invoice_id):
    return db.execute("SELECT rule, kind, amount, detail FROM findings WHERE invoice_id = ? "
                      "ORDER BY kind = 'hold' DESC, kind = 'review' DESC, rule, detail", (invoice_id,)).fetchall()


def fingerprint(total, findings):
    """Changes whenever the findings do, so an approval can't cover a problem found after it was given."""
    text = repr((total, [tuple(f) for f in findings]))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def invoice(db, invoice_id):
    row = db.execute("SELECT i.*, COALESCE(v.name, i.vendor_id) AS vendor FROM invoices i "
                     "LEFT JOIN vendors v USING (vendor_id) WHERE invoice_id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise ReviewError(f"no invoice {invoice_id}")
    findings = findings_for(db, invoice_id)
    kinds = {f["kind"] for f in findings}
    decision = next((k.upper() for k in ("hold", "review", "dispute") if k in kinds), "PAY")
    withheld = row["total"] if "hold" in kinds else min(row["total"], sum(f["amount"] for f in findings))
    mark = fingerprint(row["total"], findings)
    approvers = [r["person"] for r in db.execute(
        "SELECT DISTINCT person FROM audit_log WHERE action = 'approve' AND invoice_id = ? AND detail = ?",
        (invoice_id, mark))]
    needed = {"HOLD": 2, "PAY": 0}.get(decision, 1)
    if needed and len(approvers) >= needed:
        decision, withheld = "APPROVED", 0
    return {**dict(row), "decision": decision, "withheld": withheld, "findings": [dict(f) for f in findings],
            "approvers": approvers, "approvals_needed": needed, "fingerprint": mark}


def all_invoices(db):
    rows = [invoice(db, r["invoice_id"]) for r in db.execute("SELECT invoice_id FROM invoices").fetchall()]
    return sorted(rows, key=lambda r: (-r["withheld"], r["invoice_id"]))


def log(db, person, action, invoice_id, detail):
    person = " ".join(person.lower().split())  # 'Asha ' and 'asha' are one person, not two approvers
    if not person:
        raise ReviewError("a name is required")
    db.execute("INSERT INTO audit_log (person, action, invoice_id, detail) VALUES (?,?,?,?)",
               (person, action, invoice_id, detail))


def approve(db, invoice_id, person, seen=None):
    """Approve full payment. `seen` is the fingerprint the person was looking at."""
    current = invoice(db, invoice_id)
    if current["decision"] in ("PAY", "APPROVED"):
        raise ReviewError(f"{invoice_id} doesn't need approval")
    if seen is not None and seen != current["fingerprint"]:
        raise ReviewError("the findings changed since you opened this invoice; look again")
    log(db, person, "approve", invoice_id, current["fingerprint"])
    db.commit()
    return invoice(db, invoice_id)


def confirm_item(db, invoice_id, line_no, po_item, person):
    """Record what one line means. Specific wording is remembered for that vendor; vague wording is not."""
    line = db.execute("SELECT l.item, i.vendor_id, i.po_id FROM invoice_lines l JOIN invoices i USING (invoice_id) "
                      "WHERE invoice_id = ? AND line_no = ?", (invoice_id, line_no)).fetchone()
    if line is None:
        raise ReviewError("no such invoice line")
    if not db.execute("SELECT 1 FROM po_lines WHERE po_id = ? AND item = ?", (line["po_id"], po_item)).fetchone():
        raise ReviewError(f"{po_item} is not on {line['po_id']}")
    log(db, person, "confirm_item", invoice_id, f"{line['item']} = {po_item}")
    db.execute("INSERT OR REPLACE INTO line_answers VALUES (?,?,?)", (invoice_id, line_no, po_item))
    catalogue = [r["item"] for r in db.execute("SELECT DISTINCT item FROM po_lines")]
    if is_specific(line["item"], po_item, catalogue):
        db.execute("INSERT OR REPLACE INTO aliases VALUES (?,?,?)", (line["vendor_id"], normal(line["item"]), po_item))
    db.commit()
    run_checks(db)
    return invoice(db, invoice_id)

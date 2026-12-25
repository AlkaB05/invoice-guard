from payables.load import connect, load
from payables.match import run_checks

BASE = {
    "vendors": ["vendor_id,name,bank_account", "V1,Acme,B1", "V2,Zed,B2"],
    "po_lines": ["po_id,vendor_id,item,qty,price", "P1,V1,Bolt,100,10.00", "P2,V1,Copper wire 4,10,50.00",
                 "P2,V1,Copper wire 2.5,10,50.00"],
    "receipts": ["receipt_id,po_id,item,qty", "G1,P1,Bolt,100", "G2,P2,Copper wire 4,10", "G3,P2,Copper wire 2.5,10"],
    "invoices": ["invoice_id,vendor_id,invoice_no,po_id,date,bank_account,tax,total"],
    "invoice_lines": ["invoice_id,item,qty,price"],
}


def build(folder, invoices, lines, db=None, path=":memory:"):
    for name, rows in BASE.items():
        rows = rows + {"invoices": invoices, "invoice_lines": lines}.get(name, [])
        (folder / f"{name}.csv").write_text("\n".join(rows), encoding="utf-8")
    db = db or connect(path)
    load(db, folder)
    run_checks(db)
    return db


def findings(db):
    return {(r["invoice_id"], r["rule"]) for r in db.execute("SELECT * FROM findings")}

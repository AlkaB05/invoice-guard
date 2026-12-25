"""HTTP API and review page. Run on localhost: there is no login, so names are taken on trust."""
import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import review
from .agent import AgentError, client_from_env, investigate
from .load import connect

PAGE = Path(__file__).parent.parent / "web" / "index.html"
app = FastAPI(title="Invoice Guard")


def path():
    return os.environ.get("PAYABLES_DB", "payables.db")


def database():
    db = connect(path())
    try:
        yield db
    finally:
        db.close()


class Approval(BaseModel):
    person: str
    fingerprint: str


class Confirmation(BaseModel):
    person: str
    po_item: str


@app.exception_handler(ValueError)
def refused(request: Request, error: ValueError):
    return JSONResponse({"detail": str(error)}, status_code=409)


@app.get("/")
def page():
    return FileResponse(PAGE)


@app.get("/api/invoices")
def invoices(db=Depends(database, scope="function")):
    return review.all_invoices(db)


@app.get("/api/invoices/{invoice_id}")
def one(invoice_id: str, db=Depends(database, scope="function")):
    try:
        found = review.invoice(db, invoice_id)
    except review.ReviewError as error:
        raise HTTPException(404, str(error)) from None
    found["lines"] = [dict(r) for r in db.execute(
        "SELECT l.*, m.po_item, m.suggestion, m.score, m.how FROM invoice_lines l "
        "LEFT JOIN line_matches m USING (invoice_id, line_no) WHERE invoice_id = ?", (invoice_id,))]
    found["order"] = [r["item"] for r in db.execute("SELECT item FROM po_lines WHERE po_id = ?", (found["po_id"],))]
    found["log"] = [dict(r) for r in db.execute(
        "SELECT at, person, action, detail FROM audit_log WHERE invoice_id = ? ORDER BY id", (invoice_id,))]
    return found


@app.post("/api/invoices/{invoice_id}/approve")
def approve(invoice_id: str, body: Approval, db=Depends(database, scope="function")):
    return review.approve(db, invoice_id, body.person, body.fingerprint)


@app.post("/api/invoices/{invoice_id}/lines/{line_no}/confirm")
def confirm(invoice_id: str, line_no: int, body: Confirmation, db=Depends(database, scope="function")):
    return review.confirm_item(db, invoice_id, line_no, body.po_item, body.person)


@app.post("/api/invoices/{invoice_id}/investigate")
def ask_agent(invoice_id: str):
    db = connect(path(), read_only=True)
    try:
        return investigate(db, invoice_id, client_from_env())
    except AgentError as error:
        raise HTTPException(422, str(error)) from None
    finally:
        db.close()

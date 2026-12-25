import sqlite3
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from helpers import build, findings

from payables.agent import AgentError, investigate
from payables.api import app
from payables.load import connect
from payables.review import ReviewError, approve, confirm_item, invoice

OVERBILLED = (["A,V1,1,P1,2026-11-01,B1,0,1100"], ["A,Bolt,110,10"])
NEW_BANK = (["A,V1,1,P1,2026-11-01,HACKED,0,1000"], ["A,Bolt,100,10"])
VAGUE = (["A,V1,1,P2,2026-11-01,B1,0,500", "B,V1,2,P2,2026-11-02,B1,0,500"], ["A,copper wire,10,50", "B,copper wire,10,50"])


def test_a_held_invoice_needs_two_different_people(tmp_path):
    db = build(tmp_path, *NEW_BANK)
    assert approve(db, "A", "Asha")["decision"] == "HOLD"
    assert approve(db, "A", " asha ")["decision"] == "HOLD"
    assert approve(db, "A", "Ravi")["decision"] == "APPROVED"


def test_an_approval_does_not_cover_a_problem_found_later(tmp_path):
    db = build(tmp_path, *OVERBILLED)
    old = invoice(db, "A")["fingerprint"]
    assert approve(db, "A", "Asha", old)["decision"] == "APPROVED"
    db.execute("UPDATE vendors SET bank_account = 'B7' WHERE vendor_id = 'V1'")
    from payables.match import run_checks
    run_checks(db)
    assert invoice(db, "A")["decision"] == "HOLD"
    with pytest.raises(ReviewError, match="changed"):
        approve(db, "A", "Ravi", old)


def test_the_audit_log_cannot_be_edited(tmp_path):
    db = build(tmp_path, *OVERBILLED)
    approve(db, "A", "Asha")
    for change in ("DELETE FROM audit_log", "UPDATE audit_log SET person = 'x'"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(change)


def test_vague_wording_is_answered_once_but_not_remembered(tmp_path):
    db = build(tmp_path, *VAGUE)
    assert confirm_item(db, "A", 1, "Copper wire 4", "Asha")["decision"] == "PAY"
    assert findings(db) == {("B", "ITEM_UNSURE")}


def test_specific_wording_is_remembered_for_the_vendor(tmp_path):
    db = build(tmp_path, ["A,V1,1,P2,2026-11-01,B1,0,250", "B,V1,2,P2,2026-11-02,B1,0,250"],
               ["A,cu wire 4 sqmm coil,5,50", "B,cu wire 4 sqmm coil,5,50"])
    assert findings(db) == {("A", "ITEM_UNSURE"), ("B", "ITEM_UNSURE")}
    confirm_item(db, "A", 1, "Copper wire 4", "Asha")
    assert findings(db) == set()
    with pytest.raises(ReviewError):
        confirm_item(db, "A", 1, "Bolt", "Asha")


class FakeClient:
    """Plays back scripted model replies and records what it was sent."""

    def __init__(self, *replies):
        self.replies, self.sent, self.messages = list(replies), [], self

    def create(self, **request):
        self.sent.append(list(request["messages"]))
        name, args = self.replies.pop(0)
        return NS(content=[NS(type="tool_use", id="t", name=name, input=args)])

    def errors(self):
        return [m["content"][0]["content"] for m in self.sent[-1]
                if m["role"] == "user" and isinstance(m["content"], list) and m["content"][0]["is_error"]]


def answer(**changes):
    return "submit", {"cause": "Billed more than arrived.", "evidence": ["A", "G1"], "action": "ask_vendor",
                      "subject": "Query", "body": "We hold {{withheld}}.", **changes}


def test_agent_corrects_typed_amounts_and_invented_evidence(tmp_path):
    client = FakeClient(("get_invoice", {}), answer(evidence=["A"], body="We hold ₹999."), answer(), ("get_order", {}), answer())
    found = investigate(build(tmp_path, *OVERBILLED), "A", client)
    assert (found["body"], found["evidence"]) == ("We hold ₹100.00.", ["A", "G1"])
    assert [("typed digit" in e, "not looked up" in e) for e in client.errors()] == [(True, False), (False, True)]


def test_agent_cannot_approve_changed_bank_details(tmp_path):
    client = FakeClient(("get_invoice", {}), answer(evidence=["A"], action="approve"),
                        answer(evidence=["A"], action="escalate_fraud"))
    assert investigate(build(tmp_path, *NEW_BANK), "A", client)["action"] == "escalate_fraud"


def test_agent_gives_up_rather_than_return_a_bad_answer(tmp_path):
    with pytest.raises(AgentError, match="no valid answer"):
        investigate(build(tmp_path, *OVERBILLED), "A", FakeClient(*[answer(body="Pay 5")] * 10))


def test_agent_connection_cannot_write(tmp_path):
    build(tmp_path, *OVERBILLED, path=tmp_path / "t.db").close()
    db = connect(tmp_path / "t.db", read_only=True)
    assert "₹100.00" in investigate(db, "A")["body"]
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.execute("DELETE FROM invoices")


def test_api(tmp_path, monkeypatch):
    build(tmp_path, *VAGUE, path=tmp_path / "t.db").close()
    monkeypatch.setenv("PAYABLES_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    api = TestClient(app)
    assert "Invoice Guard" in api.get("/").text
    one = api.get("/api/invoices/A").json()
    assert one["lines"][0]["how"] == "unsure"
    assert api.post("/api/invoices/A/investigate").json()["action"] == "ask_vendor"
    assert api.post("/api/invoices/A/approve", json={"person": " ", "fingerprint": one["fingerprint"]}).status_code == 409
    done = api.post("/api/invoices/A/lines/1/confirm", json={"person": "Asha", "po_item": "Copper wire 4"}).json()
    assert done["decision"] == "PAY"
    assert api.get("/api/invoices/A").json()["log"][0]["person"] == "asha"
    assert api.post("/api/invoices/A/approve", json={"person": "Asha", "fingerprint": "x"}).status_code == 409
    assert api.get("/api/invoices/nope").status_code == 404

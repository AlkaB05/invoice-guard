import pytest
from helpers import build, findings

from payables.load import connect, financial_year, iso_date, load, number_key, paise
from payables.match import edit_distance, run_checks, rupees
from payables.resolve import is_specific, resolve_line
from payables.review import all_invoices, invoice
from payables.sample import generate


@pytest.mark.parametrize("seed", range(20))
def test_clean_wording_finds_exactly_the_planted_mistakes(tmp_path, seed):
    planted, _ = generate(tmp_path, seed=seed, messy=False)
    db = connect()
    load(db, tmp_path)
    run_checks(db)
    assert findings(db) == planted
    assert db.execute("SELECT COUNT(*) FROM rejected_rows").fetchone()[0] == 0


@pytest.mark.parametrize("seed", range(20))
def test_messy_wording_never_pays_a_planted_mistake(tmp_path, seed):
    planted, truth = generate(tmp_path, seed=seed)
    db = connect()
    load(db, tmp_path)
    run_checks(db)
    paid = {i["invoice_id"] for i in all_invoices(db) if i["decision"] == "PAY"}
    assert not paid & {i for i, _ in planted}
    for r in db.execute("SELECT * FROM line_matches WHERE po_item IS NOT NULL"):
        assert r["po_item"] == truth[r["invoice_id"], r["line_no"]]


def test_loading_the_same_batch_twice_changes_nothing(tmp_path):
    generate(tmp_path)
    db = connect()
    for _ in range(2):
        load(db, tmp_path)
        run_checks(db)
        seen = [(i["invoice_id"], i["withheld"]) for i in all_invoices(db)]
        assert len(seen) == db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
        assert db.execute("SELECT COUNT(*) FROM rejected_rows").fetchone()[0] == 0


def test_a_changed_row_is_rejected_not_overwritten(tmp_path):
    db = build(tmp_path, ["A,V1,1,P1,2026-11-01,B1,0,1000"], ["A,Bolt,100,10"])
    build(tmp_path, ["A,V1,1,P1,2026-11-01,B1,0,9000"], ["A,Bolt,100,10"], db=db)
    assert invoice(db, "A")["total"] == 100000
    assert "contradicts" in db.execute("SELECT reason FROM rejected_rows").fetchone()[0]


def test_part_billing_only_disputes_the_excess(tmp_path):
    db = build(tmp_path, ["A,V1,1,P1,2026-11-01,B1,0,600", "B,V1,7,P1,2026-11-02,B1,0,700"],
               ["A,Bolt,60,10", "B,Bolt,70,10"])
    assert invoice(db, "A")["decision"] == "PAY"
    assert (invoice(db, "B")["decision"], invoice(db, "B")["withheld"]) == ("DISPUTE", 30000)


def test_price_and_quantity_excess_are_not_double_counted(tmp_path):
    # 110 billed at 12 = 1320. Fair value is 100 at 10 = 1000. Excess is exactly 320.
    db = build(tmp_path, ["A,V1,1,P1,2026-11-01,B1,0,1320"], ["A,Bolt,110,12"])
    assert invoice(db, "A")["withheld"] == 32000


def test_mistyped_duplicate_is_reviewed_but_equal_halves_are_paid(tmp_path):
    halves = build(tmp_path, ["A,V1,42A,P1,2026-11-01,B1,0,500", "B,V1,42B,P1,2026-11-02,B1,0,500"],
                   ["A,Bolt,50,10", "B,Bolt,50,10"])
    assert findings(halves) == set()
    copies = build(tmp_path, ["A,V1,1042,P1,2026-11-01,B1,0,1000", "B,V1,1024,P1,2026-11-02,B1,0,1000"],
                   ["A,Bolt,100,10", "B,Bolt,100,10"])
    assert findings(copies) == {("B", "POSSIBLE_DUPLICATE")}


def test_same_number_next_financial_year_is_not_a_duplicate(tmp_path):
    db = build(tmp_path, ["A,V1,1,P1,2026-03-31,B1,0,500", "B,V1,1,P1,2026-04-01,B1,0,500"],
               ["A,Bolt,50,10", "B,Bolt,50,10"])
    assert findings(db) == set()


def test_unreadable_rows_are_reported_and_lines_keep_their_numbers(tmp_path):
    db = build(tmp_path, ["A,V1,1,P1,31-02-2026,B1,0,10"], ["B,Bolt,x,10", "B,Bolt,5,10"])
    assert [r["reason"] for r in db.execute("SELECT * FROM rejected_rows")] == [
        "bad date '31-02-2026'", "bad quantity 'x'"]
    assert db.execute("SELECT line_no FROM invoice_lines").fetchone()[0] == 2


def test_columns_json_renames_headers(tmp_path):
    generate(tmp_path)
    (tmp_path / "columns.json").write_text('{"vendors": {"Supplier": "vendor_id"}}')
    (tmp_path / "vendors.csv").write_text("Supplier,name,bank_account\nV9,Nine,B9")
    db = connect()
    load(db, tmp_path)
    assert db.execute("SELECT vendor_id FROM vendors").fetchone()[0] == "V9"


def test_item_matching():
    order = {"Bearing 6204": 14500, "Bearing 6205": 17000, "Steel sheet 2mm": 540000}
    assert resolve_line("2MM SHEET STEEL", 540000, order, {})[3] == "exact"
    assert resolve_line("Bearng 6205", 17000, order, {})[0] == "Bearing 6205"
    assert resolve_line("bearing", 14500, order, {})[3] == "unsure"         # could be either size
    assert resolve_line("Bearing 6209", 14500, order, {})[0] is None         # similar text, different part
    assert resolve_line("Site handling fee", 2500, order, {})[3] == "none"
    assert is_specific("brg 6204", "Bearing 6204", order)
    assert not is_specific("bearing", "Bearing 6204", order)


def test_parsing_and_edit_distance():
    assert paise("₹1,23,456.50") == 12345650
    assert rupees(12345650) == "₹1,23,456.50"
    assert rupees(5) == "₹0.05"
    assert iso_date("05/11/2026") == "2026-11-05"
    assert number_key("INV/0042") == number_key("inv-42") != number_key("INV/0043")
    assert (financial_year("2026-03-31"), financial_year("2026-04-01")) == (2025, 2026)
    assert [edit_distance("1042", x) for x in ("1042", "1024", "104", "1942", "2401")] == [0, 1, 1, 1, 3]
    for bad in ("ten", "-5", "NaN", ""):
        with pytest.raises(ValueError):
            paise(bad)

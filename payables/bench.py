"""Measure the checks on generated data. Thresholds were checked on seeds 0-49; this uses 1000 and up."""
import tempfile
from collections import Counter

from .load import connect, load
from .match import run_checks
from .review import all_invoices, confirm_item
from .sample import generate


def measure(db, planted, truth):
    c = Counter()
    for r in db.execute("SELECT * FROM line_matches"):
        if (r["invoice_id"], r["line_no"]) not in truth:
            continue
        real = truth[r["invoice_id"], r["line_no"]]
        if real:
            c["lines"] += 1
            c["auto"] += r["po_item"] == real
        c["wrong"] += r["po_item"] is not None and r["po_item"] != real
        c["asked"] += r["how"] == "unsure"
    bad = {i for i, _ in planted}
    for inv in all_invoices(db):
        if inv["invoice_id"] not in {i for i, _ in truth}:
            continue
        if inv["invoice_id"] in bad:
            c["bad"] += 1
            c["bad_paid"] += inv["decision"] == "PAY"
        else:
            c["good"] += 1
            c["good_stopped"] += inv["decision"] != "PAY"
    return c


def run(datasets=50, first_seed=1000):
    totals = {k: Counter() for k in ("exact", "similar", "month 2, no answers", "month 2, answers kept")}
    for seed in range(first_seed, first_seed + datasets):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            month1, month2 = generate(one, seed, 1), generate(two, seed, 2)
            db = connect()
            load(db, one)
            run_checks(db, fuzzy=False)
            totals["exact"] += measure(db, *month1)
            run_checks(db)
            totals["similar"] += measure(db, *month1)
            unsure = db.execute("SELECT invoice_id, line_no FROM line_matches WHERE how = 'unsure'").fetchall()
            load(db, two)
            run_checks(db)
            totals["month 2, no answers"] += measure(db, *month2)
            for r in unsure:  # a person answers month 1's questions correctly
                real = month1[1][r["invoice_id"], r["line_no"]]
                if real and db.execute("SELECT 1 FROM line_matches WHERE invoice_id = ? AND line_no = ? "
                                       "AND how = 'unsure'", tuple(r)).fetchone():
                    confirm_item(db, r["invoice_id"], r["line_no"], real, "bench")
            totals["month 2, answers kept"] += measure(db, *month2)
            db.close()
    return totals


def show(totals):
    print(f"{'':24}{'lines matched':>15}{'wrong match':>13}{'questions':>11}{'bad paid':>12}{'good stopped':>16}")
    for name, c in totals.items():
        print(f"{name:24}{c['auto'] / c['lines']:>14.1%} {c['wrong']:>12}{c['asked']:>11}"
              f"{c['bad_paid']:>6}/{c['bad']:<5}{c['good_stopped']:>8}/{c['good']}")

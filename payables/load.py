"""Load CSV exports into SQLite, batch by batch. Money is stored as integer paise, never as floats."""
import csv
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors  (vendor_id TEXT PRIMARY KEY, name TEXT NOT NULL, bank_account TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS po_lines (po_id TEXT, vendor_id TEXT, item TEXT, qty INTEGER, price INTEGER,
                                     PRIMARY KEY (po_id, item));
CREATE TABLE IF NOT EXISTS receipts (receipt_id TEXT PRIMARY KEY, po_id TEXT, item TEXT, qty INTEGER);
CREATE TABLE IF NOT EXISTS invoices (invoice_id TEXT PRIMARY KEY, vendor_id TEXT, invoice_no TEXT, number_key TEXT,
                                     fin_year INTEGER, po_id TEXT, date TEXT, bank_account TEXT,
                                     tax INTEGER, total INTEGER);
CREATE TABLE IF NOT EXISTS invoice_lines (invoice_id TEXT, line_no INTEGER, item TEXT, qty INTEGER, price INTEGER,
                                          PRIMARY KEY (invoice_id, line_no));
CREATE TABLE IF NOT EXISTS rejected_rows (file TEXT, line INTEGER, reason TEXT);

-- Worked out by the checks and rebuilt on every run.
CREATE TABLE IF NOT EXISTS line_matches (invoice_id TEXT, line_no INTEGER, po_item TEXT, suggestion TEXT,
                                         score REAL, how TEXT, PRIMARY KEY (invoice_id, line_no));
CREATE TABLE IF NOT EXISTS findings (invoice_id TEXT, rule TEXT, kind TEXT, amount INTEGER, detail TEXT);

-- Decided by people. Never rebuilt.
CREATE TABLE IF NOT EXISTS aliases (vendor_id TEXT, wording TEXT, po_item TEXT, PRIMARY KEY (vendor_id, wording));
CREATE TABLE IF NOT EXISTS line_answers (invoice_id TEXT, line_no INTEGER, po_item TEXT,
                                         PRIMARY KEY (invoice_id, line_no));
CREATE TABLE IF NOT EXISTS audit_log (id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, person TEXT NOT NULL,
                                      action TEXT NOT NULL, invoice_id TEXT, detail TEXT);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
"""


def connect(path=":memory:", read_only=False):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    if read_only:
        db.execute("PRAGMA query_only = ON")
    return db


def paise(text):
    """'₹1,23,456.50' -> 12345650"""
    cleaned = re.sub(r"[₹,\s]|Rs\.?|INR", "", text, flags=re.I)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"bad amount {text!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"bad amount {text!r}")
    return int((value * 100).quantize(Decimal(1), ROUND_HALF_UP))


def quantity(text):
    if not re.fullmatch(r"\d+", text) or int(text) == 0:
        raise ValueError(f"bad quantity {text!r}")
    return int(text)


def iso_date(text):
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"bad date {text!r}")


def number_key(invoice_no):
    """'INV/0042' and 'inv-42' are the same invoice number typed two ways."""
    parts = re.findall(r"[A-Z]+|\d+", invoice_no.upper())
    return "-".join(p.lstrip("0") or "0" if p.isdigit() else p for p in parts)


def financial_year(date):
    """Indian financial year starts in April. Vendors restart invoice numbers with it."""
    year, month = int(date[:4]), int(date[5:7])
    return year if month >= 4 else year - 1


def need(row, *columns):
    values = [(row.get(c) or "").strip() for c in columns]
    for column, value in zip(columns, values):
        if not value:
            raise ValueError(f"missing {column}")
    return values


def vendor_row(r):
    return need(r, "vendor_id", "name", "bank_account")


def po_row(r):
    po, vendor, item, qty, price = need(r, "po_id", "vendor_id", "item", "qty", "price")
    return po, vendor, item, quantity(qty), paise(price)


def receipt_row(r):
    receipt, po, item, qty = need(r, "receipt_id", "po_id", "item", "qty")
    return receipt, po, item, quantity(qty)


def invoice_row(r):
    inv, vendor, number, date, bank, tax, total = need(
        r, "invoice_id", "vendor_id", "invoice_no", "date", "bank_account", "tax", "total")
    date = iso_date(date)
    po = (r.get("po_id") or "").strip()  # may be blank: that is a finding, not a bad row
    return (inv, vendor, number, number_key(number), financial_year(date), po, date, bank,
            paise(tax), paise(total))


def invoice_line_row(r):
    inv, item, qty, price = need(r, "invoice_id", "item", "qty", "price")
    return inv, item, quantity(qty), paise(price)


FILES = {"vendors": vendor_row, "po_lines": po_row, "receipts": receipt_row,
         "invoices": invoice_row, "invoice_lines": invoice_line_row}


def load(db, folder):
    """Add one batch of CSVs. Loading the same batch twice changes nothing.

    A row that can't be read, or that contradicts a row already loaded, is recorded with its reason.
    An optional columns.json renames a system's own headers: {"invoices": {"Doc No": "invoice_no"}}.
    """
    folder = Path(folder)
    mapping_file = folder / "columns.json"
    mapping = json.loads(mapping_file.read_text(encoding="utf-8")) if mapping_file.exists() else {}
    db.execute("DELETE FROM rejected_rows")
    for table, convert in FILES.items():
        rename, line_numbers = mapping.get(table, {}), Counter()
        columns = [c["name"] for c in db.execute(f"PRAGMA table_info({table})")]
        with open(folder / f"{table}.csv", newline="", encoding="utf-8-sig") as f:
            for line, raw in enumerate(csv.DictReader(f), start=2):
                row = {rename.get(k, k): v for k, v in raw.items() if k}
                try:
                    if table == "invoice_lines":  # number first, so a bad line doesn't renumber the rest
                        line_numbers[row.get("invoice_id")] += 1
                    values = convert(row)
                    if table == "invoice_lines":
                        values = (values[0], line_numbers[values[0]], *values[1:])
                    insert(db, table, columns, values)
                except ValueError as error:
                    db.execute("INSERT INTO rejected_rows VALUES (?,?,?)", (f"{table}.csv", line, str(error)))
    db.commit()


def insert(db, table, columns, values):
    try:
        db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", tuple(values))
    except sqlite3.IntegrityError:
        same = " AND ".join(f"{c} IS ?" for c in columns)
        if not db.execute(f"SELECT 1 FROM {table} WHERE {same}", tuple(values)).fetchone():
            raise ValueError(f"contradicts a row already loaded: {values[0]}") from None

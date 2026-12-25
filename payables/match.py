"""The checks. Each rule is one SQL query that writes the invoices it catches to `findings`.

hold     something is wrong with the invoice itself: withhold all of it
review   a person has to decide
dispute  pay the invoice less the excess
"""
from .resolve import resolve_all

PRICE_TOLERANCE_PERCENT = 2
ROUNDING_PAISE = 100

HOLD_RULES = {
    "UNKNOWN_PO": """
        SELECT i.invoice_id, i.total, 'PO "' || i.po_id || '" does not exist'
        FROM invoices i WHERE NOT EXISTS (SELECT 1 FROM po_lines p WHERE p.po_id = i.po_id)""",
    "WRONG_VENDOR": """
        SELECT DISTINCT i.invoice_id, i.total, 'PO ' || i.po_id || ' was issued to ' || p.vendor_id
        FROM invoices i JOIN po_lines p ON p.po_id = i.po_id WHERE p.vendor_id <> i.vendor_id""",
    "BANK_CHANGED": """
        SELECT i.invoice_id, i.total, 'bank account differs from the vendor master'
        FROM invoices i LEFT JOIN vendors v ON v.vendor_id = i.vendor_id
        WHERE v.bank_account IS NOT i.bank_account""",
    # Same vendor, same number, same financial year. The earliest copy is the genuine one.
    "DUPLICATE": """
        SELECT invoice_id, total, 'same number as ' || first_id FROM (
            SELECT invoice_id, total,
                   FIRST_VALUE(invoice_id) OVER w AS first_id, ROW_NUMBER() OVER w AS copy
            FROM invoices
            WINDOW w AS (PARTITION BY vendor_id, number_key, fin_year ORDER BY date, invoice_id))
        WHERE copy > 1""",
}

REVIEW_RULES = {
    "ITEM_UNSURE": """
        SELECT l.invoice_id, l.qty * l.price, l.item || ' may be ' || m.suggestion
        FROM line_matches m JOIN invoice_lines l USING (invoice_id, line_no) WHERE m.how = 'unsure'""",
}

DISPUTE_RULES = {
    "ITEM_NOT_ON_PO": """
        SELECT l.invoice_id, l.qty * l.price, l.item || ' was never ordered on this PO'
        FROM line_matches m JOIN invoice_lines l USING (invoice_id, line_no) WHERE m.how = 'none'""",
    "PRICE_ABOVE_PO": f"""
        SELECT l.invoice_id, (l.price - p.price) * l.qty,
               printf('%s billed at %.2f, PO price %.2f', l.item, l.price / 100.0, p.price / 100.0)
        FROM invoice_lines l JOIN line_matches m USING (invoice_id, line_no) JOIN invoices i USING (invoice_id)
        JOIN po_lines p ON p.po_id = i.po_id AND p.item = m.po_item
        WHERE l.price * 100 > p.price * (100 + {PRICE_TOLERANCE_PERCENT})""",
    "TOTAL_WRONG": f"""
        SELECT i.invoice_id, MAX(0, i.total - i.tax - COALESCE(SUM(l.qty * l.price), 0)),
               'total does not equal lines plus tax'
        FROM invoices i LEFT JOIN invoice_lines l USING (invoice_id)
        GROUP BY i.invoice_id
        HAVING ABS(i.total - i.tax - COALESCE(SUM(l.qty * l.price), 0)) > {ROUNDING_PAISE}""",
}

# A PO is often billed in parts, so compare the running total billed with the total received.
# Held invoices and suspected duplicates don't count, or they would use up a genuine invoice's quantity.
BILLED_NOT_RECEIVED = """
    WITH received AS (SELECT po_id, item, SUM(qty) AS qty FROM receipts GROUP BY po_id, item),
    billed AS (
        SELECT l.invoice_id, m.po_item AS item, i.po_id, i.date, SUM(l.qty) AS qty
        FROM invoice_lines l JOIN line_matches m USING (invoice_id, line_no) JOIN invoices i USING (invoice_id)
        WHERE m.po_item IS NOT NULL AND i.invoice_id NOT IN (
            SELECT invoice_id FROM findings WHERE kind = 'hold' OR rule = 'POSSIBLE_DUPLICATE')
        GROUP BY l.invoice_id, m.po_item),
    running AS (SELECT *, SUM(qty) OVER (PARTITION BY po_id, item ORDER BY date, invoice_id) AS so_far FROM billed)
    SELECT b.invoice_id, MIN(b.qty, b.so_far - COALESCE(r.qty, 0)) * p.price,
           printf('%s: %d billed so far, %d received', b.item, b.so_far, COALESCE(r.qty, 0))
    FROM running b JOIN po_lines p ON p.po_id = b.po_id AND p.item = b.item
    LEFT JOIN received r ON r.po_id = b.po_id AND r.item = b.item
    WHERE b.so_far > COALESCE(r.qty, 0)"""

# SQL narrows millions of possible pairs to a few; edit_distance then runs only on those.
DUPLICATE_CANDIDATES = """
    SELECT b.invoice_id, b.total, b.number_key AS key, a.number_key AS other_key, a.invoice_id AS other_id
    FROM invoices b JOIN invoices a ON a.vendor_id = b.vendor_id AND a.po_id = b.po_id AND a.total = b.total
         AND a.fin_year = b.fin_year AND (a.date, a.invoice_id) < (b.date, b.invoice_id)
    WHERE b.invoice_id IN (SELECT invoice_id FROM findings WHERE rule = 'BILLED_NOT_RECEIVED')
    ORDER BY a.date, a.invoice_id"""


def edit_distance(a, b):
    """Fewest typing mistakes between two strings: insert, delete, replace, or swap two neighbours."""
    d = [[i + j if i * j == 0 else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def add(db, rule, kind, rows):
    db.executemany("INSERT INTO findings VALUES (?,?,?,?,?)", [(i, rule, kind, a, d) for i, a, d in rows])


def run_checks(db, fuzzy=True):
    resolve_all(db, fuzzy)
    db.execute("DELETE FROM findings")
    for kind, rules in (("hold", HOLD_RULES), ("review", REVIEW_RULES), ("dispute", DISPUTE_RULES)):
        for rule, query in rules.items():
            add(db, rule, kind, db.execute(query).fetchall())
    add(db, "BILLED_NOT_RECEIVED", "dispute", db.execute(BILLED_NOT_RECEIVED).fetchall())

    # Two equal invoices with near-identical numbers can be honest part billing (42A, 42B). They are only
    # suspicious when paying both would exceed what arrived, which is what the rule above just found.
    suspects = {}
    for r in db.execute(DUPLICATE_CANDIDATES).fetchall():
        if edit_distance(r["key"], r["other_key"]) <= 1:
            suspects.setdefault(r["invoice_id"], (r["invoice_id"], r["total"],
                                                  f"looks like {r['other_id']} with a mistyped number"))
    if suspects:
        add(db, "POSSIBLE_DUPLICATE", "review", suspects.values())
        db.execute("DELETE FROM findings WHERE rule = 'BILLED_NOT_RECEIVED'")
        add(db, "BILLED_NOT_RECEIVED", "dispute", db.execute(BILLED_NOT_RECEIVED).fetchall())
    db.commit()


def rupees(value):
    """12345650 -> '₹1,23,456.50' (Indian grouping)"""
    whole, part = divmod(value, 100)
    head, tail = str(whole)[:-3], str(whole)[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return "₹" + ",".join(groups + [tail]) + f".{part:02d}"

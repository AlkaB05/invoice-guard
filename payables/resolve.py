"""Work out which PO item an invoice line means. Vendors rarely use the buyer's exact wording.

Order of trust: wording a person has confirmed, then exact text, then similarity. A similar line is only
matched automatically when it is a strong match AND clearly better than the next one. Otherwise it goes
to a person. The answer is remembered for that vendor unless the wording could mean two items.
"""
import re

AUTO_SCORE = 0.70    # match without asking
CLEAR_LEAD = 0.12    # and only if the runner-up is at least this far behind
SUGGEST_SCORE = 0.30  # below this the line is treated as never ordered


def words(text):
    """'Steel-Sheet 2MM' -> ['steel', 'sheet', '2', 'mm']"""
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", text.lower())


def normal(text):
    return " ".join(sorted(words(text)))


def trigrams(text):
    return {f" {w} "[i:i + 3] for w in words(text) for i in range(max(1, len(w)))}


def similarity(a, b):
    """Dice coefficient on letter triples: 0 is nothing shared, 1 is identical. Ignores word order."""
    x, y = trigrams(a), trigrams(b)
    return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0


def numbers(text):
    return {w for w in words(text) if w[0].isdigit()}


def score(text, price, item, po_price):
    value = similarity(text, item)
    # 'Bearing 6204' and 'Bearing 6205' look alike but are different parts. Numbers are identity.
    if numbers(text) and numbers(item) and numbers(text) != numbers(item):
        value *= 0.3
    closeness = min(price, po_price) / max(price, po_price) if price and po_price else 0
    return 0.85 * value + 0.15 * closeness


def is_specific(text, item, catalogue):
    """False when the wording fits another item about as well: 'copper wire' when two sizes are bought."""
    chosen = score(text, 0, item, 0)
    return all(chosen - score(text, 0, other, 0) >= CLEAR_LEAD * 0.85 for other in catalogue if other != item)


def resolve_line(text, price, po_items, aliases, fuzzy=True):
    """Return (po_item, suggestion, score, how). po_items is {item: price}."""
    known = aliases.get(normal(text))
    if known in po_items:
        return known, None, 1.0, "confirmed"
    for item in po_items:
        if normal(item) == normal(text):
            return item, None, 1.0, "exact"
    if not fuzzy or not po_items:
        return None, None, 0.0, "none"
    ranked = sorted(((score(text, price, i, p), i) for i, p in po_items.items()), reverse=True)
    best, item = ranked[0]
    lead = best - (ranked[1][0] if len(ranked) > 1 else 0)
    if best >= AUTO_SCORE and lead >= CLEAR_LEAD:
        return item, None, best, "similar"
    if best >= SUGGEST_SCORE:
        return None, item, best, "unsure"
    return None, None, best, "none"


def resolve_all(db, fuzzy=True):
    orders, aliases = {}, {}
    for r in db.execute("SELECT po_id, item, price FROM po_lines"):
        orders.setdefault(r["po_id"], {})[r["item"]] = r["price"]
    for r in db.execute("SELECT * FROM aliases"):
        aliases.setdefault(r["vendor_id"], {})[r["wording"]] = r["po_item"]
    answers = {(r["invoice_id"], r["line_no"]): r["po_item"] for r in db.execute("SELECT * FROM line_answers")}
    db.execute("DELETE FROM line_matches")
    for r in db.execute("SELECT l.*, i.po_id, i.vendor_id FROM invoice_lines l JOIN invoices i USING (invoice_id)"
                        ).fetchall():
        if r["po_id"] in orders:
            answer = answers.get((r["invoice_id"], r["line_no"]))
            match = (answer, None, 1.0, "confirmed") if answer else resolve_line(
                r["item"], r["price"], orders[r["po_id"]], aliases.get(r["vendor_id"], {}), fuzzy)
            db.execute("INSERT INTO line_matches VALUES (?,?,?,?,?,?)", (r["invoice_id"], r["line_no"], *match))

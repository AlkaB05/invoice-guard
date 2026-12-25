"""Generate made-up purchasing data with known mistakes, and vendors who word items their own way."""
import csv
import random
from pathlib import Path

ITEMS = {"Steel sheet 2mm": 5400, "Steel sheet 3mm": 7900, "Copper wire 2.5 sqmm": 780, "Copper wire 4 sqmm": 1190,
         "Bearing 6204": 145, "Bearing 6205": 170, "Packing carton large": 32, "Packing carton small": 18,
         "Hydraulic oil 68": 2150, "Safety gloves nitrile": 95, "Welding rod 3.15mm": 310, "Hex bolt M12": 14}
NAMES = ["Meridian Metals", "Kaveri Packaging", "Northline Tools", "Suraj Electricals", "Bluepeak Oils"]
SHORT = {"steel": "stl", "sheet": "sht", "copper": "cu", "bearing": "brg", "packing": "pkg", "carton": "ctn",
         "hydraulic": "hyd", "safety": "sfty", "welding": "weld", "large": "lg", "small": "sm", "gloves": "glove"}
MISTAKES = ["UNKNOWN_PO", "WRONG_VENDOR", "BANK_CHANGED", "DUPLICATE", "POSSIBLE_DUPLICATE", "ITEM_NOT_ON_PO",
            "PRICE_ABOVE_PO", "BILLED_NOT_RECEIVED", "TOTAL_WRONG"]


def reword(item, rng):
    """How another company's system might name the same item."""
    parts = item.split()
    kind = rng.choice(["same", "same", "shorten", "typo", "reorder", "drop", "extra"])
    if kind == "shorten":
        parts = [SHORT.get(p.lower(), p) if rng.random() < 0.7 else p for p in parts]
    elif kind == "typo":
        at = rng.randrange(1, len(parts[0]) - 1)
        parts[0] = parts[0][:at] + parts[0][at + 1:]
    elif kind == "reorder":
        parts = parts[1:] + parts[:1]
    elif kind == "drop":
        parts = parts[:-1]
    elif kind == "extra":
        parts = parts + [rng.choice(["ISI", "pcs", "grade A"])]
    return " ".join(parts).upper() if rng.random() < 0.4 else " ".join(parts)


def generate(folder, seed=7, month=1, orders=60, messy=True):
    """Write one month of CSVs. Returns (planted mistakes, what each invoice line really is)."""
    naming = random.Random(f"names-{seed}")  # a vendor keeps its wording from month to month
    vendors = [(f"V{n}", name, f"XXXX{4100 + n}") for n, name in enumerate(NAMES, 1)]
    wording = {(v[0], i): reword(i, naming) if messy else i for v in vendors for i in ITEMS}
    rng = random.Random(f"orders-{seed}-{month}")
    po_lines, receipts, invoices, lines, planted, truth = [], [], [], [], set(), {}

    def add_invoice(vendor, number, po, day, bank, items, extra=0):
        invoice_id = f"R{month}{len(invoices) + 1:03d}"
        net = sum(q * p for _, q, p in items)
        tax = round(net * 0.18, 2)
        invoices.append((invoice_id, vendor[0], number, po, f"{day:02d}-{month:02d}-2026", bank, f"{tax:.2f}",
                         f"{net + tax + extra:.2f}"))
        for n, (item, qty, price) in enumerate(items, 1):
            lines.append((invoice_id, wording.get((vendor[0], item), item), qty, f"{price:.2f}"))
            truth[invoice_id, n] = item if item in ITEMS else None
        return invoice_id

    chosen = dict(zip(rng.sample(range(orders), 2 * len(MISTAKES)), MISTAKES * 2))
    for n in range(orders):
        vendor, po, mistake = rng.choice(vendors), f"PO{month}{101 + n}", chosen.get(n)
        items = [(i, rng.randint(10, 80), ITEMS[i]) for i in rng.sample(list(ITEMS), rng.randint(1, 4))]
        for item, qty, price in items:
            po_lines.append((po, vendor[0], item, qty, f"{price:.2f}"))
            receipts.append((f"G{month}{len(receipts) + 1:04d}", po, item, qty))
        serial = month * 1000 + n * 7 + 12
        number, day, bank, extra = f"INV/{serial}", rng.randint(1, 20), vendor[2], 0
        billed, billed_po, biller, first = list(items), po, vendor, items[0]
        if mistake == "UNKNOWN_PO":
            billed_po = f"PO{9000 + n}"
        elif mistake == "WRONG_VENDOR":
            biller = rng.choice([v for v in vendors if v != vendor])
            bank = biller[2]
        elif mistake == "BANK_CHANGED":
            bank = "XXXX9999"
        elif mistake == "ITEM_NOT_ON_PO":
            billed.append(("Site handling fee", 1, 2500))
        elif mistake == "PRICE_ABOVE_PO":
            billed[0] = (first[0], first[1], round(first[2] * 1.12, 2))
        elif mistake == "BILLED_NOT_RECEIVED":
            billed[0] = (first[0], first[1] + 6, first[2])
        elif mistake == "TOTAL_WRONG":
            extra = 990
        elif mistake is None and first[1] % 2 == 0 and len(items) < 3:  # an honest PO billed in two halves
            half = [(i, q // 2, p) for i, q, p in items]
            add_invoice(vendor, number + "A", po, day, bank, half)
            number, billed = number + "B", half
        invoice_id = add_invoice(biller, number, billed_po, day, bank, billed, extra)
        if mistake == "DUPLICATE":
            invoice_id = add_invoice(vendor, f"inv-0{serial}", po, day + 5, bank, billed)
        elif mistake == "POSSIBLE_DUPLICATE":
            invoice_id = add_invoice(vendor, number[:-1], po, day + 5, bank, billed)
        if mistake:
            planted.add((invoice_id, mistake))

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name, header, rows in [
        ("vendors", "vendor_id,name,bank_account", vendors),
        ("po_lines", "po_id,vendor_id,item,qty,price", po_lines),
        ("receipts", "receipt_id,po_id,item,qty", receipts),
        ("invoices", "invoice_id,vendor_id,invoice_no,po_id,date,bank_account,tax,total", invoices),
        ("invoice_lines", "invoice_id,item,qty,price", lines),
    ]:
        with open(folder / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header.split(","))
            writer.writerows(rows)
    return planted, truth

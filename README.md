# Invoice Guard

Checks vendor invoices against purchase orders and goods receipts **before they are paid**, sends the doubtful ones to a person, and has an AI agent investigate and draft the email to the vendor.

Companies lose money in accounts payable in ordinary ways: the same invoice paid twice, a price above the agreed one, goods billed but never delivered, a fraudster's bank account on a genuine-looking invoice. The usual control is a *three-way match* of order, receipt and invoice. It is hard in practice because vendors don't use the buyer's wording: `STL SHT 2MM` and `Steel sheet 2mm` are one item, while `Bearing 6204` and `Bearing 6205` are two.

![Review page](docs/review.png)

## Results

`python -m payables bench` runs 50 generated datasets that were not used while choosing the thresholds:

| | Lines matched automatically | Wrong matches | Questions for a person | Bad invoices paid | Good invoices stopped |
| --- | ---: | ---: | ---: | ---: | ---: |
| Exact wording only | 45.5% | 0 | n/a | 0 of 900 | 2,181 of 2,811 |
| Similarity matching | 93.4% | 0 | 529 | 0 of 900 | 397 of 2,811 |
| Month 2, answers not kept | 94.2% | 0 | 446 | 0 of 900 | 354 of 2,887 |
| Month 2, answers kept | 97.3% | 0 | 177 | 0 of 900 | 167 of 2,887 |

The data is made up, by a generator in this repo. Real vendors will be messier, so treat these as a regression test, not a forecast.

## How it works

```mermaid
flowchart LR
  A[CSV exports] --> B[Load and validate]
  B --> C[Match item wording]
  C --> D[SQL checks]
  D -->|clean| E[Pay]
  D -->|doubtful| F[Review page]
  F -->|names confirmed| C
  F --> G[AI agent: cause and draft email]
  F -->|approved| E
```

| Rule | Catches | Result |
| --- | --- | --- |
| `UNKNOWN_PO`, `WRONG_VENDOR` | PO doesn't exist, or belongs to someone else | hold |
| `BANK_CHANGED` | bank account differs from the vendor master | hold |
| `DUPLICATE` | same vendor, number and financial year (`INV/0042` = `inv-42`) | hold |
| `POSSIBLE_DUPLICATE` | same order and amount, number one typo away, and paying both exceeds what arrived | review |
| `ITEM_UNSURE` | wording could mean something on the PO, but isn't certain | review |
| `ITEM_NOT_ON_PO` | item was never ordered | dispute that line |
| `PRICE_ABOVE_PO` | unit price more than 2% above the PO | dispute the difference |
| `BILLED_NOT_RECEIVED` | running total billed exceeds the total received | dispute the excess |
| `TOTAL_WRONG` | total isn't lines plus tax | dispute the excess |

**Hold** withholds the invoice until two different people approve it. **Review** and **dispute** need one.

## Run it

Python 3.10+.

```bash
pip install -r requirements.txt
python -m payables sample data           # made-up month with 18 planted mistakes
python -m payables check data            # load and check
python -m payables serve                 # review page on http://localhost:8000
python -m payables sample feb --month 2  # a second batch; history and answers carry over
python -m payables check feb
python -m payables bench
python -m pytest                         # 60 tests
```

`investigate` and the Investigate button use a Claude agent when `ANTHROPIC_API_KEY` is set, and a fixed template otherwise.

## Design choices

**Matching**
- Letter-triple similarity plus price, with one hard rule: if the numbers in two names differ, they are treated as different parts.
- A match is automatic only if it is strong *and* clearly ahead of the runner-up. Otherwise a person is asked.
- Answers are remembered per vendor, but only for wording that can mean one thing. The benchmark exposed this: remembering "copper wire" for a vendor selling two sizes produced wrong matches.

**Controls**
- An approval stores a fingerprint of the findings. If a new problem appears later, the approval no longer counts.
- The audit log is append-only, enforced by database triggers.
- Money is integer paise. Batches can be loaded twice safely, and rows that can't be read are listed with a reason.

**The agent**
- It has three read-only lookups on a read-only connection, and one way to finish.
- It never writes a figure. It writes placeholders like `{{withheld}}` and code fills them in.
- It must cite records, and only ones it looked up. It can't recommend paying an invoice with changed bank details.
- These limits are code, not prompt text. A bad answer goes back with the reason, and after ten turns it fails rather than return one.

## Limits

- Not run on a real company's books. The agent loop is tested with scripted replies, not yet with a live API key.
- No login: names on the review page are taken on trust, so it runs on localhost only.
- Withheld amounts for disputes leave out GST on the excess. Credit notes, returns, units of measure and currencies are not handled.
- Duplicates with a different number *and* a different PO are not caught as duplicates.

## Code

`load.py` CSV to SQLite · `resolve.py` item wording · `match.py` SQL rules · `review.py` approvals and log · `agent.py` the agent · `api.py` and `web/` review page · `sample.py`, `bench.py` test data and measurement

Built by [Alka Bhawini](https://github.com/AlkaB05) with AI-assisted development (Claude).

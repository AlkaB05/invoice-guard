"""Check vendor invoices before they are paid."""
import argparse
import os
import sys
from collections import Counter

from . import bench
from .agent import client_from_env, investigate
from .load import connect, load
from .match import run_checks, rupees
from .review import all_invoices
from .sample import generate


def main():
    parser = argparse.ArgumentParser(prog="payables", description=__doc__)
    parser.add_argument("--db", default=os.environ.get("PAYABLES_DB", "payables.db"))
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="write a made-up month of CSVs")
    sample.add_argument("folder")
    sample.add_argument("--month", type=int, default=1, choices=range(1, 4))
    commands.add_parser("check", help="load a folder of CSVs and run every check").add_argument("folder")
    commands.add_parser("investigate", help="have the agent look into one invoice").add_argument("invoice_id")
    commands.add_parser("serve", help="open the review page on localhost:8000")
    commands.add_parser("bench", help="measure the checks on 50 generated datasets")
    args = parser.parse_args()

    if args.command == "sample":
        planted, _ = generate(args.folder, month=args.month)
        print(f"Wrote {args.folder} with {len(planted)} planted mistakes")
    elif args.command == "check":
        db = connect(args.db)
        load(db, args.folder)
        run_checks(db)
        rows = all_invoices(db)
        print(f"{len(rows)} invoices:", ", ".join(f"{n} {d.lower()}" for d, n in
                                                  Counter(r["decision"] for r in rows).most_common()))
        print(f"Withheld {rupees(sum(r['withheld'] for r in rows))} of {rupees(sum(r['total'] for r in rows))}")
        for r in db.execute("SELECT * FROM rejected_rows"):
            print(f"Not loaded: {r['file']} line {r['line']}: {r['reason']}")
    elif args.command == "investigate":
        try:
            found = investigate(connect(args.db, read_only=True), args.invoice_id, client_from_env())
        except ValueError as error:
            sys.exit(str(error))
        print(f"Cause: {found['cause']}\nEvidence: {', '.join(found['evidence'])}\nSuggested action: {found['action']}"
              f"\n\nSubject: {found['subject']}\n\n{found['body']}")
    elif args.command == "serve":
        import uvicorn
        os.environ["PAYABLES_DB"] = args.db
        uvicorn.run("payables.api:app", host="127.0.0.1", port=8000)
    else:
        bench.show(bench.run())


main()

import argparse
import json
import os
import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

from .dataset import CONFIG, pilot_cases
from .ledger import decode_receipt, record_usage
from .providers import PROMPTS
from .run import OFFLINE, PARTITIONS, freeze_record, read_seed, report


def write_json(path, data):
    """Publish complete UTF-8 JSON once. Identical repeat writes are safe."""
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = (
        json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode()
    with NamedTemporaryFile(dir=dest.parent, delete=False) as temp:
        name = temp.name
        try:
            temp.write(content)
        except BaseException:
            temp.close()
            os.unlink(name)
            raise
    try:
        try:
            os.link(name, dest)
        except FileExistsError:
            if dest.read_bytes() != content:
                raise ValueError(
                    f"An artifact already exists with different content: {dest}"
                )
    finally:
        os.unlink(name)


def main():
    parser = argparse.ArgumentParser(prog="aegvanta-bench")
    subs = parser.add_subparsers(dest="command", required=True)
    export = subs.add_parser("dataset", help="Export a pilot observation partition")
    export.add_argument("--partition", choices=PARTITIONS, required=True)
    freeze = subs.add_parser(
        "freeze",
        help="Commit an offline final-evaluation protocol before revealing observations",
    )
    run = subs.add_parser("run", help="Evaluate an offline provider")
    for sub in (freeze, run):
        sub.add_argument("--provider", choices=OFFLINE, required=True)
        sub.add_argument("--condition", choices=PROMPTS, default="grounded")
    for sub in (freeze, run, export):
        sub.add_argument("--out", required=True)
    freeze.add_argument("--profile", choices=CONFIG["experiments"], required=True)
    freeze.add_argument("--seed-file", required=True)
    freeze.add_argument("--repeats", type=int, default=1)
    run.add_argument(
        "--profile", choices=("pilot", *CONFIG["experiments"]), default="pilot"
    )
    run.add_argument(
        "--partition", choices=(*PARTITIONS, "held_out"), default="development"
    )
    run.add_argument("--repeats", type=int, default=1)
    run.add_argument("--freeze-file")
    run.add_argument("--seed-file")
    meter = subs.add_parser(
        "meter", help="Import an existing usage receipt into the shared local ledger"
    )
    meter.add_argument("--receipt", required=True)
    meter.add_argument("--database", required=True)
    args = parser.parse_args()
    try:
        if args.command == "dataset":
            data = {
                "profile": "pilot",
                "partition": args.partition,
                "cases": [
                    {
                        "case_id": c.case_id,
                        "observation": c.observation,
                    }
                    for c in pilot_cases(args.partition)
                ],
            }
        elif args.command == "freeze":
            data = freeze_record(
                args.profile,
                args.provider,
                args.condition,
                read_seed(args.seed_file),
                args.repeats,
            )
        elif args.command == "run":
            data = report(
                args.profile,
                args.partition,
                args.provider,
                args.condition,
                args.freeze_file,
                args.seed_file,
                args.repeats,
            )
        else:
            receipt = decode_receipt(Path(args.receipt).read_bytes())
            print("Estimated usage in USD:", record_usage(args.database, receipt))
            return
        write_json(args.out, data)
        print(args.out)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        ArithmeticError,
        RecursionError,
        sqlite3.Error,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()

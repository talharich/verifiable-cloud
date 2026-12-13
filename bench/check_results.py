#!/usr/bin/env python3
"""bench/results/ holds REAL proofs only. Fails (exit 1) if any CSV under bench/results/ has a row that is
fake, dev mode, or of unknown dev-mode status.

Per row, the label columns decide:
  workers / worker_kind   fake, stub, dummy or dev  -> FAIL (not a real worker)
  dev_mode                anything but false/0      -> FAIL (true = fake proof; empty/null/unknown = unknown)
  mode                    dev                       -> FAIL; real -> ok. Other values (e.g. E3's all_public)
                                                       are not a dev-mode label.
A file with none of these labels (no dev_mode, no mode dev|real, no real worker_kind) is UNKNOWN -> FAIL:
nothing says its numbers come from real proofs.
Comment lines starting with '#' are skipped. Fake / stub / dev data belongs in infra/results/.

  .venv/bin/python bench/check_results.py [DIR]      (default bench/results)
"""
import csv
import sys
from collections import Counter
from pathlib import Path

FAKE_WORKERS = {"fake", "stub", "dummy", "dev"}
FALSE = {"false", "0", "no"}


def check_file(path: Path) -> list[str]:
    with open(path, newline="") as f:
        rows = list(csv.DictReader(line for line in f if not line.startswith("#")))
    if not rows:
        return []
    cols = set(rows[0])
    problems: Counter = Counter()
    labelled = 0
    for r in rows:
        row_labelled = False
        for col in ("workers", "worker_kind"):
            if col in cols:
                v = (r[col] or "").strip().lower()
                if v in FAKE_WORKERS:
                    problems[f"{col}={v} (not a real worker)"] += 1
                if v == "real":
                    row_labelled = True
        if "dev_mode" in cols:
            v = (r["dev_mode"] or "").strip().lower()
            if v in FALSE:
                row_labelled = True
            else:
                problems[f"dev_mode={v or 'empty'} ({'fake proof' if v in ('true', '1', 'yes') else 'unknown'})"] += 1
                row_labelled = True
        if "mode" in cols:
            v = (r["mode"] or "").strip().lower()
            if v == "dev":
                problems["mode=dev (dev mode: fake proof)"] += 1
                row_labelled = True
            elif v == "real":
                row_labelled = True
        labelled += row_labelled
    if labelled < len(rows):
        problems["no dev_mode / mode dev|real / worker_kind real label (dev-mode status unknown)"] += len(rows) - labelled
    return [f"{n} of {len(rows)} rows: {what}" for what, n in problems.items()]


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent / "results")
    files = sorted(root.rglob("*.csv"))
    bad = 0
    for f in files:
        probs = check_file(f)
        rel = f.relative_to(root.parent) if root.parent in f.parents else f
        if probs:
            bad += 1
            print(f"FAIL {rel}")
            for p in probs:
                print(f"     {p}")
        else:
            print(f"ok   {rel}")
    print(f"\n{len(files)} CSV file(s), {bad} failing. bench/results/ is for real proofs only; "
          "fake/stub/dev rows go to infra/results/.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

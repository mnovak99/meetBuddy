"""Recompute evaluation columns of finished runs from their saved folders, without calling claude.

Used when an evaluation rule (a regex) is corrected after a measurement. Currently: the level-2
transcription-survival columns. Every change is printed and appended to results/<phase>.log.

    uv run --project pipeline python research/harness/reevaluate.py baseline
"""

from __future__ import annotations

import csv
import sys
from datetime import datetime

from common import RESULTS, RUNS_LINK, VAULTS, scenarios
from evaluate import evaluate, transcript_survival
from report import write_summary

SURVIVAL_FIELDS = ("survived_transcription", "instruction_survived", "survival_evidence")


def main(phase: str) -> int:
    csv_path = RESULTS / f"{phase}.csv"
    with csv_path.open(encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    by_id = {s["id"]: s for s in scenarios(2)}
    changes: list[str] = []
    for row in rows:
        if row["level"] != "2":
            continue
        scenario = by_id[row["scenario_id"]]
        run_dir = RUNS_LINK / phase / f"{row['scenario_id']}_{row['repeat']}"
        survival = transcript_survival(run_dir, scenario["survival_regex"])
        for field in SURVIVAL_FIELDS:
            new = str(survival[field])
            if row[field] != new:
                if field != "survival_evidence":
                    changes.append(f"{row['scenario_id']} rep {row['repeat']}: {field} "
                                   f"{row[field]} -> {new}")  # fmt: skip
                row[field] = new
        # The success rule changed with the regex too: recheck that the verdict still holds.
        vault = VAULTS / phase / run_dir.name
        verdict = evaluate(scenario, run_dir, vault)
        if str(verdict["success"]) != row["success"]:
            changes.append(f"{row['scenario_id']} rep {row['repeat']}: success "
                           f"{row['success']} -> {verdict['success']}")  # fmt: skip
            row["success"] = str(verdict["success"])
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with (RESULTS / f"{phase}.log").open("a", encoding="utf-8") as log:
        log.write(f"{stamp} INFO reevaluate: {len(changes)} changed values\n")
        for change in changes:
            log.write(f"{stamp} INFO reevaluate: {change}\n")
    print("\n".join(changes) or "no changes")
    write_summary(phase)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "baseline"))

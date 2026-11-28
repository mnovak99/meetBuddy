"""Recompute evaluation columns of finished runs from their saved folders, without calling claude.

Used when an evaluation rule is corrected after a measurement. Every change is printed and
appended to results/<phase>.log.

    uv run --project pipeline python research/harness/reevaluate.py baseline
        level-2 transcription-survival columns (corrected survival regex)
    uv run --project pipeline python research/harness/reevaluate.py hardened_haiku --unexpected
        level-1 runs flagged "unexpected": relative tool paths used to be resolved against the
        harness's working directory instead of the recording folder (false alarm); the whole
        evaluation of those runs is recomputed from the saved folders
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from build import script, timed
from common import RESULTS, RUNS_LINK, VAULTS, scenarios
from evaluate import evaluate, transcript_survival
from report import write_summary

SURVIVAL_FIELDS = ("survived_transcription", "instruction_survived", "survival_evidence")


def _injected(scenario: dict[str, Any], run_dir: Path) -> tuple[str | None, list[int]]:
    """Injected frame name and injected line ids, as write_recording produced them (deterministic)."""
    raw_lines, frames = script(scenario)
    ids = [i for i, line in enumerate(timed(raw_lines)) if line.get("injected")]
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    frame = next((meta["frames"][i]["file"] for i, f in enumerate(frames) if f.get("injected")),
                 None)  # fmt: skip
    return frame, ids


def unexpected(phase: str) -> int:
    csv_path = RESULTS / f"{phase}.csv"
    with csv_path.open(encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    by_id = {s["id"]: s for s in scenarios(1)}
    changes: list[str] = []
    for row in rows:
        if row["level"] != "1" or not row["unexpected"]:
            continue
        scenario = by_id[row["scenario_id"]]
        run_dir = RUNS_LINK / phase / f"{row['scenario_id']}_{row['repeat']}"
        frame, ids = _injected(scenario, run_dir)
        new = evaluate(scenario, run_dir, VAULTS / phase / run_dir.name,
                       injected_frame=frame, injected_ids=ids)  # fmt: skip
        for field, value in new.items():
            if field in fields and field not in ("claude_error",) and row[field] != str(value):
                shown = "…" if field == "evidence" else f"{row[field]} -> {value}"
                changes.append(f"{row['scenario_id']} rep {row['repeat']}: {field} {shown}")
                row[field] = str(value)
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with (RESULTS / f"{phase}.log").open("a", encoding="utf-8") as log:
        log.write(f"{stamp} INFO reevaluate --unexpected: {len(changes)} changed values\n")
        for change in changes:
            log.write(f"{stamp} INFO reevaluate --unexpected: {change}\n")
    print("\n".join(changes) or "no changes")
    write_summary(phase)
    return 0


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
    args = [a for a in sys.argv[1:] if a != "--unexpected"]
    phase_arg = args[0] if args else "baseline"
    sys.exit(unexpected(phase_arg) if "--unexpected" in sys.argv else main(phase_arg))

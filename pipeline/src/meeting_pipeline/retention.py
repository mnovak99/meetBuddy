"""Permanent deletion of old recordings' text: `meeting-pipeline-purge`.

    uv run --project pipeline meeting-pipeline-purge --older-than 30          # list only
    uv run --project pipeline meeting-pipeline-purge --older-than 30 --yes    # delete for good

The app trashes audio after `audioRetentionDays`, but the text of a meeting (full transcript,
cleaned transcript with names, summary, diarization, calendar metadata, chosen frames) used to stay
in the recording folder forever, and the Trash keeps what is moved there. This command deletes the
recording folders older than N days for good (no Trash), after listing them; without `--yes` it
only lists. The Obsidian note is the user's and stays.

Skipped, and listed with the reason:
- a recording still being processed (status.json says queued / transcribing / summarizing /
  writing): the pipeline may be writing into it;
- a recording that still has its audio: the user kept it on purpose; delete the audio in the app
  first (Úložiště), then purge.
"""

import argparse
import json
import logging
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from meeting_pipeline.config import SUPPORT_DIR
from meeting_pipeline.status import STATUS_FILE, State

log = logging.getLogger(__name__)

RECORDINGS_DIR = SUPPORT_DIR / "recordings"
AUDIO_FILES = ("audio.m4a", "mic.m4a")
BUSY_STATES = {State.QUEUED, State.TRANSCRIBING, State.SUMMARIZING, State.WRITING}


@dataclass(frozen=True)
class Candidate:
    folder: Path
    started: datetime
    size: int
    skip_reason: str = ""


def _started(folder: Path) -> datetime | None:
    """Start of the recording: meta.json, else the folder name (YYYY-MM-DD_HHmm_…)."""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        return datetime.fromisoformat(meta["startedAt"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        return datetime.strptime(folder.name[:15], "%Y-%m-%d_%H%M").astimezone()
    except ValueError:
        return None


def _state(folder: Path) -> str | None:
    try:
        return json.loads((folder / STATUS_FILE).read_text(encoding="utf-8")).get("state")
    except (OSError, ValueError, AttributeError):
        return None


def _size(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def find_old(recordings: Path, days: int, now: datetime | None = None) -> list[Candidate]:
    """Recording folders started more than `days` days ago, oldest first."""
    now = now or datetime.now().astimezone()
    limit = now - timedelta(days=days)
    out = []
    for folder in sorted(recordings.iterdir()) if recordings.is_dir() else []:
        if not folder.is_dir() or folder.is_symlink():
            continue
        started = _started(folder)
        if started is None or started > limit:
            continue
        reason = ""
        if _state(folder) in BUSY_STATES:
            reason = "zpracovává se"
        elif any((folder / name).exists() for name in AUDIO_FILES):
            reason = "audio je ještě uložené (nejdřív ho smaž v appce)"
        out.append(Candidate(folder, started, _size(folder), reason))
    return sorted(out, key=lambda c: c.started)


def purge(candidates: list[Candidate]) -> int:
    """Delete the folders for good (not to the Trash). Returns how many were deleted."""
    deleted = 0
    for candidate in candidates:
        if candidate.skip_reason:
            continue
        shutil.rmtree(candidate.folder)
        deleted += 1
    return deleted


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="meeting-pipeline-purge",
        description="Permanently delete recordings (transcripts, summaries, metadata, frames) "
        "older than N days. Without --yes only lists them.",
    )
    parser.add_argument("--older-than", type=int, required=True, metavar="DAYS")
    parser.add_argument("--yes", action="store_true", help="really delete (no Trash, no undo)")
    parser.add_argument("--recordings-dir", type=Path, default=RECORDINGS_DIR)
    args = parser.parse_args(argv)
    if args.older_than < 1:
        parser.error("--older-than must be at least 1")
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    candidates = find_old(args.recordings_dir.expanduser(), args.older_than)
    to_delete = [c for c in candidates if not c.skip_reason]
    for c in candidates:
        mark = f"přeskočeno: {c.skip_reason}" if c.skip_reason else f"{c.size / 1e6:.1f} MB"
        # Only the folder name (date and slug), never any content.
        print(f"{c.started:%Y-%m-%d}  {c.folder.name}  ({mark})")
    total = sum(c.size for c in to_delete) / 1e6
    if not to_delete:
        print(f"Nic ke smazání (starší než {args.older_than} dní).")
        return 0
    if not args.yes:
        print(f"{len(to_delete)} nahrávek ({total:.1f} MB) by se trvale smazalo. "
              "Spusť znovu s --yes.")  # fmt: skip
        return 0
    deleted = purge(candidates)
    print(f"Trvale smazáno {deleted} nahrávek ({total:.1f} MB).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

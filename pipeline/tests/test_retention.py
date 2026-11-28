"""Permanent deletion of old recordings' text (research H6). Synthetic folders only."""

import json
from datetime import datetime, timedelta
from pathlib import Path

from meeting_pipeline.retention import find_old, main

NOW = datetime(2026, 11, 28, 12, 0).astimezone()


def _recording(root: Path, name: str, days_ago: int, *, state="done", audio=False) -> Path:
    folder = root / name
    (folder / "frames").mkdir(parents=True)
    started = NOW - timedelta(days=days_ago)
    (folder / "meta.json").write_text(json.dumps({"startedAt": started.isoformat()}))
    (folder / "status.json").write_text(json.dumps({"state": state}))
    for artifact in ("transcript.json", "cleaned.json", "summary.json", "diarization.json"):
        (folder / artifact).write_text("{}")
    (folder / "frames" / "100000.jpg").write_bytes(b"jpeg")
    if audio:
        (folder / "audio.m4a").write_bytes(b"aac")
    return folder


def test_only_old_finished_recordings_without_audio_are_deleted(tmp_path: Path) -> None:
    old = _recording(tmp_path, "2026-09-01_1000_old", 88)
    recent = _recording(tmp_path, "2026-11-20_1000_recent", 8)
    busy = _recording(tmp_path, "2026-09-02_1000_busy", 87, state="transcribing")
    kept_audio = _recording(tmp_path, "2026-09-03_1000_audio", 86, audio=True)

    candidates = find_old(tmp_path, 30, now=NOW)
    assert [c.folder for c in candidates] == [old, busy, kept_audio]
    assert [bool(c.skip_reason) for c in candidates] == [False, True, True]

    assert main(["--older-than", "30", "--recordings-dir", str(tmp_path)]) == 0
    assert old.exists()  # without --yes nothing is deleted

    assert main(["--older-than", "30", "--recordings-dir", str(tmp_path), "--yes"]) == 0
    assert not old.exists()  # gone for good, not in the Trash
    assert recent.exists() and busy.exists() and kept_audio.exists()


def test_age_falls_back_to_the_folder_name(tmp_path: Path) -> None:
    folder = tmp_path / "2026-08-01_0900_bez-meta"
    folder.mkdir()
    (folder / "transcript.json").write_text("{}")

    assert [c.folder for c in find_old(tmp_path, 30, now=NOW)] == [folder]


def test_missing_recordings_folder_is_not_an_error(tmp_path: Path) -> None:
    assert main(["--older-than", "7", "--recordings-dir", str(tmp_path / "none"), "--yes"]) == 0

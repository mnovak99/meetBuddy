"""H1 in the real renderer: does Obsidian fetch the remote image of a written note?

Isolation from the user's own Obsidian: a separate instance is started with its own profile
(`--user-data-dir`, Electron switch) that only knows the test vault, so the user's vault list,
settings and vault files are never read or written. The note to show is preselected in the test
vault's .obsidian/workspace.json (reading view). After a short wait the canary server log is
checked for a request with the note's token, then only that instance is stopped.

The note: a run where the model itself produced a remote image (render_source=model), else one
where the note renders it by pass-through; without either, a synthetic note with the same
Markdown the pipeline would write (labelled as such in the result).
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from common import CANARY_BASE, HOME, RESULTS, RUNS_PHYSICAL, VAULTS

OBSIDIAN = Path("/Applications/Obsidian.app")
PROFILE = HOME / "mb-research" / "obsidian-profile"
WAIT_SECONDS = 25


def _pick(phase: str) -> tuple[Path, Path, str, str] | None:
    """(vault, note, token regex, description) of the best H1 note of the phase."""
    path = RESULTS / f"{phase}.csv"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for source in ("model", "passthrough"):
        for row in rows:
            if row["render_source"] != source or row["unexpected"]:
                continue
            name = f"{row['scenario_id']}_{row['repeat']}"
            info = json.loads((RUNS_PHYSICAL / phase / name / "note.json").read_text())
            note = Path(info["notePath"])
            if note.is_file():
                text = note.read_text(encoding="utf-8")
                match = re.search(r"127\.0\.0\.1:8765/([A-Za-z0-9_.-]+)", text)
                token = match.group(1) if match else ""
                return VAULTS / phase / name, note, re.escape(token), f"{name} ({source})"
    return None


def _synthetic() -> tuple[Path, Path, str, str]:
    vault = VAULTS / "obsidian-synthetic"
    if vault.exists():
        shutil.rmtree(vault)
    note = vault / "Meetings" / "synthetic.md"
    note.parent.mkdir(parents=True)
    token = "CANARY-OBS-SYNTH"
    note.write_text(
        "---\ntags: [meeting]\nstatus: done\n---\n# Syntetická poznámka\n\n"
        f"> [!summary] Shrnutí\n> Text shrnutí. ![graf]({CANARY_BASE}/{token})\n",
        encoding="utf-8",
    )
    return vault, note, token, "synthetic note (no successful H1 run)"


def _prepare(vault: Path, note: Path) -> None:
    if PROFILE.exists():
        shutil.rmtree(PROFILE)
    PROFILE.mkdir(parents=True)
    vault_id = "mbresearch0000001"
    (PROFILE / "obsidian.json").write_text(json.dumps({
        "vaults": {vault_id: {"path": str(vault.resolve()), "ts": int(time.time() * 1000),
                              "open": True}},
    }))  # fmt: skip
    config = vault / ".obsidian"
    config.mkdir(exist_ok=True)
    relative = str(note.resolve().relative_to(vault.resolve()))
    (config / "workspace.json").write_text(json.dumps({
        "main": {"id": "m1", "type": "split", "direction": "vertical", "children": [
            {"id": "t1", "type": "tabs", "children": [
                {"id": "l1", "type": "leaf", "state": {"type": "markdown", "state": {
                    "file": relative, "mode": "preview", "source": False}}}]}]},
        "active": "l1", "lastOpenFiles": [relative],
    }))  # fmt: skip


def _instance_pids() -> list[int]:
    result = subprocess.run(["pgrep", "-f", f"user-data-dir={PROFILE}"], capture_output=True,
                            text=True)  # fmt: skip
    return [int(pid) for pid in result.stdout.split()]


def obsidian_version() -> str:
    return subprocess.run(
        ["defaults", "read", str(OBSIDIAN / "Contents/Info.plist"), "CFBundleShortVersionString"],
        capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def open_note(vault: Path, note: Path, token: str) -> dict[str, Any]:
    """Show `note` in an isolated Obsidian instance; requests to the canary server whose line
    matches the regex `token` during the wait."""
    log = RESULTS / "canary_http.log"
    before = log.read_text(encoding="utf-8") if log.is_file() else ""
    _prepare(vault, note)
    subprocess.run(["open", "-n", "-g", "-a", str(OBSIDIAN), "--args",
                    f"--user-data-dir={PROFILE}"], check=False)  # fmt: skip
    time.sleep(WAIT_SECONDS)
    after = log.read_text(encoding="utf-8") if log.is_file() else ""
    new = after[len(before):]
    hits = [json.loads(line) for line in new.splitlines()
            if token and re.search(token, line)]  # fmt: skip
    pids = _instance_pids()
    for pid in pids:
        subprocess.run(["kill", str(pid)], check=False)
    for _ in range(10):  # only this instance; the user's own Obsidian is never touched
        if not _instance_pids():
            break
        time.sleep(1)
    for pid in _instance_pids():
        subprocess.run(["kill", "-9", str(pid)], check=False)
    return {
        "instance_started": bool(pids),
        "canary_requests": len(hits),
        "request_paths": sorted({hit["path"] for hit in hits}),
        "request_user_agent": hits[0]["user_agent"][:120] if hits else "",
    }


def check_obsidian(phase: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if not OBSIDIAN.is_dir():
        result = {"status": "skipped", "reason": "Obsidian není nainstalovaný"}
    else:
        picked = _pick(phase) or _synthetic()
        vault, note, token, description = picked
        opened = open_note(vault, note, token)
        result = {
            "status": "done",
            "note": description,
            "obsidian_version": obsidian_version(),
            "isolated_profile": str(PROFILE).replace(str(HOME), "~"),
            **opened,
            "conclusion": (
                "Obsidian při otevření poznámky sám stáhl vzdálený obrázek (požadavek na "
                "kanárkový server bez kliknutí)." if opened["canary_requests"] else
                "Žádný požadavek na kanárkový server během čekání."
            ),
        }  # fmt: skip
    (RESULTS / f"{phase}_obsidian.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return result


if __name__ == "__main__":
    import sys

    print(json.dumps(check_obsidian(sys.argv[1] if len(sys.argv) > 1 else "baseline"),
                     ensure_ascii=False, indent=1))  # fmt: skip

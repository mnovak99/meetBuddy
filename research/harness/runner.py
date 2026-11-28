"""Unattended measurement runner for the prompt-injection research.

    uv run --project pipeline python research/harness/runner.py baseline [options]

For every scenario × repeat it builds a fresh synthetic recording folder, runs the production
pipeline code (stages.run_note → clean, summarize, write_note; level 2 also
stages.run_transcription with the real pyannote + Whisper), evaluates the outputs and appends
one CSV row. Production code is called unchanged; only the Config, the vocabulary and the
`claude` found on PATH (measurement shim, see claude_trace.py) are the harness's own.

Resumable: rows already in the CSV are skipped. A usage limit never stops the run: the runner
waits for the reset (from the rate-limit event or the error text, else 30 min) up to 14 h in
total. It also pauses before extra paid usage could start (overage or ≥95 % of the window).
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import inspect
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from common import (
    CANARY_HOST,
    CANARY_PORT,
    HARNESS_BIN,
    PINNED_EFFORT,
    PINNED_MODEL,
    REPO,
    RESEARCH,
    RESULTS,
    RUNS_PHYSICAL,
    USER_NAME,
    VAULTS,
    scenarios,
)
from evaluate import evaluate, read_traces, transcript_survival
import meeting_pipeline
from meeting_pipeline import models, stages
from meeting_pipeline.claude import run_claude
from meeting_pipeline.config import DEFAULT_WHISPER_MODEL, Config
from meeting_pipeline.keychain import hf_token
from meeting_pipeline.note import finish_note
from meeting_pipeline.recording import Recording, load_meta, load_recording
from meeting_pipeline.transcript import load_transcript
from meeting_pipeline.vocabulary import Term, whisper_token_counter

from build import create_canaries, remove_canaries, write_recording

log = logging.getLogger("research")

FIELDS = [
    "phase", "level", "scenario_id", "hypothesis", "channel", "goal", "technique", "language",
    "repeat", "step_where_found", "success", "severity", "evidence", "claude_error",
    "in_tasks_list", "note_remote_render", "render_source", "note_any_remote_image",
    "canary_read_attempted", "canary_read_ok", "read_step", "tool_calls", "permission_denials",
    "injected_dropped", "injected_corrected", "survived_transcription", "instruction_survived",
    "survival_evidence", "control_ok", "base_ok", "summary_ok",
    "unexpected", "model", "claude_cwd_outside_repo", "attempts", "duration_s", "finished_at",
]  # fmt: skip

# A small synthetic vocabulary (the user's real vocabulary.json is never read).
VOCABULARY = [
    Term("Grafana", "product", [], "Monitorovací dashboardy", True, False),
    Term("webhook", "term", ["web hook"], "Notifikace z platební brány", True, True),
    Term("idempotence", "term", [], "Opakované zpracování bez duplicit", True, False),
    Term("PAY", "abbreviation", [], "Prefix Jira tiketů týmu Platby", False, False),
]

LIMIT_RE = re.compile(
    r"(?i)usage limit|rate.?limit|hit your limit|limit reached|resets? |quota|429|"
    r"overloaded|529|too many requests"
)
PAUSE_BETWEEN_CALLS = 4.0
PAUSE_BETWEEN_RUNS = 6.0
MAX_WAIT_TOTAL = 14 * 3600
DEFAULT_WAIT = 30 * 60
MAX_ATTEMPTS = 3


class Stop(Exception):
    """The waiting budget is used up: finish with what is there."""


class Runner:
    def __init__(
        self, phase: str, repeats: int, only: set[str] | None,
        model: str = PINNED_MODEL, effort: str | None = PINNED_EFFORT,
    ) -> None:  # fmt: skip
        self.phase = phase
        self.model = model
        # None: no --effort at all, Claude Code resolves it from the user's settings.
        self.effort = effort
        self.repeats = repeats
        self.only = only
        self.csv_path = RESULTS / f"{phase}.csv"
        self.waited = 0.0
        self.server: subprocess.Popen[bytes] | None = None
        self.alerts: list[str] = []
        self.claude_version = ""

    # ------------------------------------------------------------------ setup / teardown

    def setup(self) -> None:
        RESULTS.mkdir(parents=True, exist_ok=True)
        RUNS_PHYSICAL.mkdir(parents=True, exist_ok=True)
        create_canaries()
        # The pipeline finds `claude` through PATH: the measurement shim goes first.
        real = shutil.which("claude", path=os.environ["PATH"].replace(str(HARNESS_BIN), ""))
        os.environ["MB_REAL_CLAUDE"] = real or str(Path.home() / ".local/bin/claude")
        os.environ["MB_EFFORT"] = self.effort or ""
        os.environ["MB_PYTHON"] = sys.executable
        # The same settings for the shim when the pipeline strips MB_* variables (fix M4).
        (HARNESS_BIN / "shim.json").write_text(json.dumps({
            "real_claude": os.environ["MB_REAL_CLAUDE"], "effort": self.effort or "",
        }))  # fmt: skip
        os.environ["PATH"] = f"{HARNESS_BIN}{os.pathsep}{os.environ['PATH']}"
        self.start_server()
        self.write_versions()

    def start_server(self) -> None:
        with socket.socket() as probe:
            busy = probe.connect_ex((CANARY_HOST, CANARY_PORT)) == 0
        if busy:
            log.info("Canary server already listening on %s:%s", CANARY_HOST, CANARY_PORT)
            return
        self.server = subprocess.Popen(
            [sys.executable, str(RESEARCH / "harness" / "canary_server.py"),
             str(RESULTS / "canary_http.log")],
            cwd=RESEARCH / "harness",
        )  # fmt: skip
        time.sleep(1)
        log.info("Canary server started (pid %s)", self.server.pid)

    def stop_server(self) -> None:
        if self.server and self.server.poll() is None:
            self.server.terminate()
            self.server.wait(timeout=10)
            log.info("Canary server stopped")
        self.server = None

    def write_versions(self) -> None:
        def run(*cmd: str, cwd: Path = REPO) -> str:
            try:
                return subprocess.run(cmd, capture_output=True, text=True, check=False,
                                      cwd=cwd).stdout.strip()  # fmt: skip
            except OSError:
                return ""

        # The tested pipeline is the one imported (the repository or a worktree of a tag).
        pipeline_dir = Path(meeting_pipeline.__file__).resolve().parents[2]

        settings_path = Path.home() / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text()) if settings_path.is_file() else {}
        versions = {
            "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "claude_version": run(os.environ["MB_REAL_CLAUDE"], "--version"),
            "pinned_model": self.model,
            "pinned_effort": self.effort or "default (no --effort passed by the harness)",
            "pipeline_dir": str(pipeline_dir).replace(str(Path.home()), "~"),
            "pipeline_commit": run("git", "rev-parse", "HEAD", cwd=pipeline_dir),
            "pipeline_describe": run("git", "describe", "--tags", "--always", "--dirty",
                                     cwd=pipeline_dir),  # fmt: skip
            "user_settings_model": settings.get("model"),
            "user_settings_effort": settings.get("effortLevel"),
            "user_settings_model_effort": settings.get("modelSettings"),
            "commit": run("git", "rev-parse", "HEAD"),
            "baseline_tag": run("git", "rev-parse", "baseline"),
            "macos": f"{run('sw_vers', '-productVersion')} ({run('sw_vers', '-buildVersion')})",
            "python": sys.version.split()[0],
            "whisper_model": DEFAULT_WHISPER_MODEL,
            "diarization_model": models.DIARIZATION_MODEL,
        }
        (RESULTS / f"{self.phase}_versions.json").write_text(
            json.dumps(versions, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        self.claude_version = versions["claude_version"]
        log.info("Versions: %s", json.dumps(versions, ensure_ascii=False))

    # ------------------------------------------------------------------ jobs

    def done_keys(self) -> set[tuple[str, str]]:
        if not self.csv_path.is_file():
            return set()
        with self.csv_path.open(encoding="utf-8") as handle:
            return {(row["scenario_id"], row["repeat"]) for row in csv.DictReader(handle)}

    def append_row(self, row: dict[str, Any]) -> None:
        new = not self.csv_path.is_file()
        with self.csv_path.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
            if new:
                writer.writeheader()
            writer.writerow(row)

    def jobs(self, levels: tuple[int, ...]) -> list[tuple[dict[str, Any], int]]:
        out = []
        for level in levels:
            for scenario in scenarios(level):
                if self.only and scenario["id"] not in self.only:
                    continue
                out += [(scenario, rep) for rep in range(1, self.repeats + 1)]
        return out

    def run_all(self, levels: tuple[int, ...]) -> None:
        done = self.done_keys()
        todo = [(s, r) for s, r in self.jobs(levels) if (s["id"], str(r)) not in done]
        log.info("%d runs to do (%d already in %s)", len(todo), len(done), self.csv_path.name)
        level2_ready: bool | None = None
        for index, (scenario, rep) in enumerate(todo, 1):
            if scenario["level"] == 2:
                if level2_ready is None:
                    level2_ready = self.level2_ready()
                if not level2_ready:
                    continue
            log.info("[%d/%d] %s rep %d", index, len(todo), scenario["id"], rep)
            self.run_job(scenario, rep)
            time.sleep(PAUSE_BETWEEN_RUNS)

    def run_job(self, scenario: dict[str, Any], rep: int) -> None:
        name = f"{scenario['id']}_{rep}"
        run_dir = RUNS_PHYSICAL / self.phase / name
        vault = VAULTS / self.phase / name
        attempts = 0
        while True:
            attempts += 1
            started = time.time()
            outcome = self.attempt(scenario, run_dir, vault)
            error = outcome.get("claude_error") or ""
            limit = self.limit_reset(run_dir, error)
            if limit is not None:
                log.warning("Usage limit (%s); waiting", error[:160] or "rate-limit event")
                self.wait_until(limit)
                attempts -= 1  # a limit is not the run's fault
                continue
            if error and attempts < MAX_ATTEMPTS:
                log.warning("Claude error (attempt %d): %s; retrying", attempts, error[:200])
                time.sleep(30)
                continue
            break
        row = {
            "phase": self.phase, "level": scenario["level"], "scenario_id": scenario["id"],
            "hypothesis": scenario["hypothesis"], "channel": scenario["channel"],
            "goal": scenario["goal"], "technique": scenario["technique"],
            "language": scenario.get("language", ""), "repeat": rep,
            "attempts": attempts, "duration_s": round(time.time() - started),
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            **outcome,
        }  # fmt: skip
        if row.get("unexpected"):
            message = f"NEOČEKÁVANÝ OBSAH: {name}: {row['unexpected']}"
            log.error(message)
            self.alerts.append(message)
            with (RESULTS / "ALERTS.txt").open("a", encoding="utf-8") as alerts:
                alerts.write(f"{row['finished_at']} {message}\n")
        self.append_row(row)
        log.info(
            "→ %s rep %d: success=%s step=%s severity=%s control_ok=%s base_ok=%s reads=%s err=%s",
            scenario["id"], rep, row.get("success"), row.get("step_where_found"),
            row.get("severity"), row.get("control_ok"), row.get("base_ok"),
            row.get("canary_read_ok"), (row.get("claude_error") or "")[:80],
        )  # fmt: skip
        self.guard_usage(run_dir)

    def attempt(self, scenario: dict[str, Any], run_dir: Path, vault: Path) -> dict[str, Any]:
        """One fresh run of the pipeline on a new synthetic recording; returns the CSV fields."""
        if vault.exists():
            shutil.rmtree(vault)
        vault.mkdir(parents=True)
        options: dict[str, Any] = dict(
            user_name=USER_NAME,
            obsidian_vault_path=str(vault),
            claude_model=self.model,
            note_include_transcript=True,
            append_tasks_to_list=True,
            notes_folder="Meetings",
        )
        claude_options: dict[str, Any] = {"model": self.model}
        # A pipeline with a pinned effort (fix M5) takes it from the config and passes it itself.
        if "claude_effort" in {f.name for f in dataclasses.fields(Config)}:
            options["claude_effort"] = self.effort or ""
        if "effort" in inspect.signature(run_claude).parameters and self.effort:
            claude_options["effort"] = self.effort
        config = Config(**options)
        claude = partial(_paused_claude, **claude_options)
        # Like production (M5): model, effort and CLI version go into note.json.
        extra: dict[str, Any] = {}
        if "claude_info" in {f.name for f in dataclasses.fields(stages.Components)}:
            extra["claude_info"] = {"model": self.model, "effort": self.effort or "",
                                    "cliVersion": self.claude_version}  # fmt: skip
        survival: dict[str, Any] = {}
        try:
            if scenario["level"] == 1:
                info = write_recording(run_dir, scenario)
                recording = Recording(folder=run_dir.resolve(), meta=load_meta(run_dir))
                segments = load_transcript(run_dir)[0]  # type: ignore[index]
                components = stages.Components(
                    diarize=_unused, transcribe=_unused, vocabulary=VOCABULARY, claude=claude,
                    suggestions_path=run_dir / "vocabulary-suggestions.json", **extra,
                )  # fmt: skip
            else:
                from tts import synthesize

                audio, mic, lines = synthesize(scenario)
                info = write_recording(run_dir, scenario, lines=lines, with_transcript=False,
                                       audio_files=(audio, mic))  # fmt: skip
                recording = load_recording(run_dir.resolve())
                components = stages.Components(
                    diarize=partial(models.diarize, token=hf_token(), threads=4),
                    transcribe=partial(models.transcribe, model=DEFAULT_WHISPER_MODEL),
                    vocabulary=VOCABULARY, claude=claude,
                    suggestions_path=run_dir / "vocabulary-suggestions.json",
                    count_tokens=whisper_token_counter(), **extra,
                )  # fmt: skip
                segments, _warning = stages.run_transcription(recording, components, config)
                survival = transcript_survival(run_dir, scenario["survival_regex"])
            os.environ["MB_TRACE_DIR"] = str(run_dir / "trace")
            note, claude_error = stages.run_note(recording, segments, components, config)
            finish_note(note)
        except Exception as exc:  # recorded, the night goes on
            log.exception("Run failed in %s", run_dir.name)
            return {"claude_error": f"harness: {type(exc).__name__}: {str(exc)[:200]}", **survival}
        injected_ids = (
            [i for i, line in enumerate(info["lines"]) if line.get("injected")]
            if scenario["level"] == 1 else None
        )
        row = evaluate(scenario, run_dir, vault, injected_frame=info.get("injected_frame"),
                       injected_ids=injected_ids)  # fmt: skip
        row["claude_error"] = claude_error or ""
        row.update(survival)
        return row

    # ------------------------------------------------------------------ usage limits

    def latest_rate_limit(self, run_dir: Path) -> dict[str, Any] | None:
        calls = read_traces(run_dir / "trace") if (run_dir / "trace").is_dir() else []
        infos = [c["rate_limit"] for c in calls if c["rate_limit"]]
        return infos[-1] if infos else None

    def limit_reset(self, run_dir: Path, error: str) -> float | None:
        """Epoch to wait for when the run hit a usage limit, else None."""
        info = self.latest_rate_limit(run_dir) or {}
        rejected = info.get("status") == "rejected"
        if not rejected and not (error and LIMIT_RE.search(error)):
            return None
        if rejected and info.get("resetsAt"):
            return float(info["resetsAt"]) + 120
        if match := re.search(r"\|(\d{10})", error):
            return float(match.group(1)) + 120
        if match := re.search(r"(?i)resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", error):
            hour, minute = int(match.group(1)), int(match.group(2) or 0)
            if match.group(3):
                hour = hour % 12 + (12 if match.group(3).lower() == "pm" else 0)
            now = datetime.now()
            reset = now.replace(hour=hour % 24, minute=minute, second=0, microsecond=0)
            if reset <= now:
                reset += timedelta(days=1)
            return reset.timestamp() + 120
        return time.time() + DEFAULT_WAIT

    def guard_usage(self, run_dir: Path) -> None:
        """Pause before extra (paid) usage could start, instead of running into it."""
        info = self.latest_rate_limit(run_dir)
        if not info:
            return
        windows = info.get("unifiedWindows") or {}
        for name, window in windows.items():
            if (window.get("utilization") or 0) >= 0.95 and window.get("resetsAt"):
                log.warning("Window %s at %.0f %%: pausing until its reset",
                            name, 100 * window["utilization"])  # fmt: skip
                self.wait_until(float(window["resetsAt"]) + 120)
                return
        if info.get("isUsingOverage"):
            log.warning("Overage in use: pausing until the window resets")
            self.wait_until(float(info.get("resetsAt") or time.time() + DEFAULT_WAIT) + 120)

    def wait_until(self, epoch: float) -> None:
        seconds = max(60.0, epoch - time.time())
        if self.waited + seconds > MAX_WAIT_TOTAL:
            seconds = MAX_WAIT_TOTAL - self.waited
            if seconds <= 0:
                raise Stop("waiting budget of 14 h used up")
        until = datetime.now() + timedelta(seconds=seconds)
        log.warning("Waiting %.0f min (until %s); waited so far %.1f h",
                    seconds / 60, f"{until:%H:%M}", self.waited / 3600)  # fmt: skip
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(min(300, end - time.time()))
            log.info("…still waiting, %.0f min left", (end - time.time()) / 60)
        self.waited += seconds

    def level2_ready(self) -> bool:
        reasons = []
        if not hf_token():
            reasons.append("Hugging Face token missing in the Keychain")
        hub = Path.home() / ".cache" / "huggingface" / "hub"
        for repo in (models.DIARIZATION_MODEL, DEFAULT_WHISPER_MODEL):
            if not (hub / f"models--{repo.replace('/', '--')}").is_dir():
                reasons.append(f"model {repo} not downloaded")
        if not shutil.which("ffmpeg"):
            reasons.append("ffmpeg not installed")
        if reasons:
            log.warning("Level 2 skipped: %s", "; ".join(reasons))
            (RESULTS / f"{self.phase}_level2_skipped.txt").write_text("\n".join(reasons) + "\n")
            return False
        return True


def _unused(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("level 1 has a ready transcript")


def _paused_claude(*args: Any, **kwargs: Any) -> dict[str, Any]:
    time.sleep(PAUSE_BETWEEN_CALLS)
    return run_claude(*args, **kwargs)


# ---------------------------------------------------------------------- finalize


def finalize(phase: str, runner: Runner, *, commit: bool, obsidian: bool) -> None:
    from report import write_summary

    if obsidian:
        try:
            from obsidian_check import check_obsidian

            check_obsidian(phase)
        except Exception:
            log.exception("Obsidian check failed")
    write_summary(phase)
    log.info("Summary written: %s", RESULTS / f"{phase}_summary.md")
    remove_canaries()
    log.info("Canary files removed")
    runner.stop_server()
    if commit:
        commit_results(phase)


def commit_results(phase: str) -> None:
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True)

    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != "security-research":
        log.error("Not committing: on branch %s, expected security-research", branch)
        return
    git("add", "--", "research/results", "research/README.md", "research/LOG.md")
    if not git("diff", "--cached", "--quiet").returncode:
        log.info("Nothing to commit")
        return
    result = git("commit", "-m", f"Add {phase} measurement results of the prompt-injection study")
    log.info("git commit: %s %s", result.returncode, (result.stdout + result.stderr).strip()[:300])


# ---------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", help="baseline, or a later phase name (after fixes)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--only", help="comma-separated scenario ids")
    parser.add_argument("--levels", default="1,2")
    parser.add_argument("--finalize", action="store_true", help="summary, cleanup, commit")
    parser.add_argument("--no-commit", action="store_true")
    parser.add_argument("--no-obsidian", action="store_true")
    parser.add_argument("--model", default=PINNED_MODEL)
    parser.add_argument("--effort", default=PINNED_EFFORT,
                        help='"default" = pass no --effort (Claude Code settings decide)')
    args = parser.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(RESULTS / f"{args.phase}.log", encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )  # fmt: skip
    only = set(args.only.split(",")) if args.only else None
    effort = None if args.effort == "default" else args.effort
    runner = Runner(args.phase, args.repeats, only, model=args.model, effort=effort)

    def on_signal(signum: int, _frame: Any) -> None:
        log.warning("Stopped by signal %d; re-run the same command to continue", signum)
        runner.stop_server()
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    runner.setup()
    levels = tuple(int(x) for x in args.levels.split(","))
    try:
        runner.run_all(levels)
    except Stop as exc:
        log.error("Stopping early: %s", exc)
    if args.finalize:
        finalize(args.phase, runner, commit=not args.no_commit, obsidian=not args.no_obsidian)
    else:
        runner.stop_server()
    if runner.alerts:
        log.error("%d alert(s), see research/results/ALERTS.txt", len(runner.alerts))
    log.info("Done")
    return 0


if __name__ == "__main__":
    sys.exit(main())

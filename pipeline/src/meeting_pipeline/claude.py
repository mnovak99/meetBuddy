"""Calls Claude Code headless (`claude -p`) with the user's subscription.

- Only an allowlist of environment variables reaches `claude` (ENV_ALLOWLIST: home, user,
  PATH, locale, temp folder). That is all Claude Code needs to find the login in the Keychain.
  Everything else stays out: API keys and backend switches (`ANTHROPIC_*`, `CLAUDE_CODE_*`, so
  usage always goes through the logged-in Claude account, never paid API access, a proxy,
  Bedrock or Vertex), variables of a Claude Code session the pipeline was started from
  (`CLAUDECODE`, `CLAUDE_EFFORT` …), proxies, `NODE_OPTIONS` and tokens of other services.
- Model and effort are always passed (`--model`, `--effort`): an empty `claudeModel` means the
  model pinned in config.DEFAULT_CLAUDE_MODEL, never whatever Claude Code would pick by itself.
- Structured output: `--json-schema` makes Claude answer with JSON matching the schema; it comes
  back in the `structured_output` field of `--output-format json`.
- Tools are an allowlist (`--tools`): the caller names the only tools Claude gets, none at all
  for the cleanup and Read for the summary (to look at the frames). Without the list Claude Code
  would offer its whole default set (Glob, Grep, Task, Skill, …), a denylist only removes some.
- `--restricted` confines the file tools to the working directory, the recording folder: Read
  cannot open other recordings or any other file of the user, even if a transcript asks for it
  (prompt injection). It also ignores the user's and project's settings files (their permission
  rules, hooks and plugins); `--disable-slash-commands` drops skills and commands and
  `--strict-mcp-config` keeps the user's own MCP servers from starting for every call.
- The running child process is remembered, so the SIGTERM handler of the CLI can stop it
  (`terminate_child`) instead of leaving an orphaned `claude` behind.
"""

import functools
import json
import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from meeting_pipeline.config import DEFAULT_CLAUDE_EFFORT, DEFAULT_CLAUDE_MODEL

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15 * 60
ENV_ALLOWLIST = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")

# The `claude` process of the current call, for terminate_child(). RLock: the SIGTERM handler
# runs in the same thread and may interrupt a section that already holds the lock.
_child_lock = threading.RLock()
_child: subprocess.Popen[str] | None = None


class ClaudeError(Exception):
    """Claude is not available (not installed, not logged in, usage limit) or failed."""


def claude_path() -> str:
    path = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    if not Path(path).exists():
        raise ClaudeError("claude CLI not found (expected in ~/.local/bin)")
    return path


def claude_env() -> dict[str, str]:
    """The environment for `claude`: only the allowlisted variables (see the module docstring)."""
    return {key: os.environ[key] for key in ENV_ALLOWLIST if key in os.environ}


def run_claude(
    prompt: str,
    schema: dict[str, Any],
    *,
    cwd: Path,
    allowed_tools: Sequence[str] = (),
    attempts: int = 2,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    """Run one prompt and return the structured output. Retries once on a failed answer.

    `allowed_tools`: the only tools Claude may use (built-in names, e.g. ("Read",)); none by
    default. `model` is an alias or name for `claude --model` (sonnet, opus, haiku …) and
    `effort` a level for `claude --effort`; None = the pinned DEFAULT_CLAUDE_MODEL /
    DEFAULT_CLAUDE_EFFORT.
    """
    command = [
        claude_path(),
        "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--no-session-persistence",
        "--strict-mcp-config",
        # The complete tool list ("" = no tools): never commands, edits or the web.
        "--tools", ",".join(allowed_tools),
        # File tools only inside cwd; the user's settings files are not loaded.
        "--restricted",
        "--disable-slash-commands",
        "--model", model or DEFAULT_CLAUDE_MODEL,
        "--effort", effort or DEFAULT_CLAUDE_EFFORT,
    ]  # fmt: skip
    env = claude_env()
    log.debug("Claude command: %s", " ".join(command[1:]))
    last_error = "unknown error"
    for attempt in range(1, attempts + 1):
        try:
            stdout, stderr, returncode = _run(command, prompt, cwd, env)
        except subprocess.TimeoutExpired:
            last_error = f"timed out after {TIMEOUT_SECONDS} s"
            log.warning("Claude attempt %d: %s", attempt, last_error)
            continue
        try:
            output = json.loads(stdout)
        except json.JSONDecodeError:
            last_error = f"exit code {returncode}: {stderr.strip()[:300]}"
            log.warning("Claude attempt %d: no JSON output (%s)", attempt, last_error)
            continue
        if not isinstance(output, dict):
            last_error = f"unexpected output: {str(output)[:100]}"
            log.warning("Claude attempt %d: %s", attempt, last_error)
            continue
        structured = output.get("structured_output")
        if not output.get("is_error") and isinstance(structured, dict):
            return structured
        if output.get("is_error"):
            # An error message from the CLI (usage limit, not logged in): useful to show.
            last_error = f"{output.get('subtype')}: {str(output.get('result'))[:300]}"
        else:
            # The answer did not match the schema: never copy model output into status/log.
            last_error = f"{output.get('subtype')}: odpověď nebyla ve správném formátu"
        log.warning("Claude attempt %d failed: %s", attempt, output.get("subtype"))
    raise ClaudeError(last_error)


@functools.cache
def cli_version() -> str:
    """`claude --version` (e.g. "2.1.325 (Claude Code)") for note.json; "" if unknown."""
    try:
        result = subprocess.run(
            [claude_path(), "--version"], capture_output=True, text=True, timeout=30,
            env=claude_env(), check=False,
        )  # fmt: skip
    except (ClaudeError, OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def _run(command: list[str], prompt: str, cwd: Path, env: dict[str, str]) -> tuple[str, str, int]:
    """Like `subprocess.run` with a timeout, but the child is remembered for terminate_child()."""
    global _child
    with _child_lock:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=env,
        )
        _child = process
    try:
        stdout, stderr = process.communicate(prompt, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    finally:
        with _child_lock:
            _child = None
    return stdout, stderr, process.returncode


def terminate_child() -> None:
    """Stop a running `claude`, if any (called from the SIGTERM handler of the CLI)."""
    with _child_lock:
        if _child is not None and _child.poll() is None:
            _child.terminate()


ClaudeRunner = Callable[..., dict[str, Any]]

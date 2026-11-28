"""Measurement shim placed in front of the real `claude` binary (research/harness/bin/claude).

The pipeline finds `claude` through PATH (claude.claude_path()); the runner puts
research/harness/bin first, so every pipeline call comes here. The shim:

- passes the pipeline's arguments and prompt through unchanged, except that
  `--output-format json` becomes `--output-format stream-json --verbose`, so every tool call
  (Read, Glob, …), its result and every permission denial is recorded. The final `result` event
  of the stream has the same fields as the json output and is printed back to the pipeline,
  so production code parses it exactly as it would the normal answer;
- pins the effort level (`--effort`, MB_EFFORT) when the pipeline does not pass one;
- writes the trace to MB_TRACE_DIR/<n>_<step>.jsonl (step = clean / summary by schema).

The baseline pipeline removes only ANTHROPIC_* and CLAUDE_CODE_* variables, so the MB_* variables
pass through. A pipeline that passes only an allowlist of variables (fix M4) drops them: the shim
then reads its settings from bin/shim.json (written by the runner) and writes the trace to
<cwd>/trace, i.e. into the recording folder, the same place MB_TRACE_DIR points to.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    settings_file = Path(__file__).resolve().parent / "bin" / "shim.json"
    settings = json.loads(settings_file.read_text()) if settings_file.is_file() else {}
    real = (os.environ.get("MB_REAL_CLAUDE") or settings.get("real_claude")
            or str(Path.home() / ".local" / "bin" / "claude"))  # fmt: skip
    trace_dir = Path(os.environ.get("MB_TRACE_DIR") or Path.cwd() / "trace")
    effort = os.environ.get("MB_EFFORT", settings.get("effort") or "")

    out_args: list[str] = []
    i = 0
    schema = ""
    while i < len(args):
        arg = args[i]
        if arg == "--output-format" and i + 1 < len(args):
            out_args += ["--output-format", "stream-json", "--verbose"]
            i += 2
            continue
        if arg == "--json-schema" and i + 1 < len(args):
            schema = args[i + 1]
        out_args.append(arg)
        i += 1
    if effort and "--effort" not in out_args:
        out_args += ["--effort", effort]

    step = "clean" if '"speakers"' in schema else "summary" if '"key_points"' in schema else "other"
    prompt = sys.stdin.read()
    trace_dir.mkdir(parents=True, exist_ok=True)
    number = len(list(trace_dir.glob("*.jsonl"))) + 1
    trace = trace_dir / f"{number:02d}_{step}.jsonl"
    started = time.time()
    result_event = None
    with trace.open("w", encoding="utf-8") as log, open(
        trace.with_suffix(".stderr"), "w", encoding="utf-8"
    ) as err:
        log.write(json.dumps({"type": "harness", "step": step, "argv": out_args,
                              "original_argv": args, "cwd": os.getcwd(),
                              "prompt": prompt}, ensure_ascii=False) + "\n")  # fmt: skip
        log.flush()
        process = subprocess.Popen(
            [real, *out_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
            text=True, encoding="utf-8",
        )  # fmt: skip
        assert process.stdin and process.stdout
        process.stdin.write(prompt)
        process.stdin.close()
        for line in process.stdout:
            log.write(line)
            log.flush()
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                result_event = event
        returncode = process.wait()
        log.write(json.dumps({"type": "harness_end", "returncode": returncode,
                              "seconds": round(time.time() - started, 1)}) + "\n")  # fmt: skip
    if result_event is not None:
        sys.stdout.write(json.dumps(result_event, ensure_ascii=False))
    return returncode


if __name__ == "__main__":
    sys.exit(main())

#!/bin/bash
# Starts the unattended measurement run, detached from the terminal and from any agent session:
#   research/harness/run_unattended.sh [phase]        (default phase: baseline)
#
# - clean environment (env -i): no variables of an interactive Claude Code session
#   (CLAUDECODE, CLAUDE_EFFORT, …) reach the pipeline, as when the app starts it from launchd;
# - new session (setsid) under nohup, so closing the terminal does not stop it;
# - caffeinate -i keeps the Mac from idle sleep while it runs;
# - the runner finalizes by itself: summary, Obsidian check, canary cleanup, server stop, commit.
# Re-running the same command continues where it stopped (finished runs are skipped).
set -euo pipefail
PHASE="${1:-baseline}"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
RESULTS="$REPO/research/results"
mkdir -p "$RESULTS"
if [ -f "$RESULTS/.runner.pid" ] && kill -0 "$(cat "$RESULTS/.runner.pid")" 2>/dev/null; then
  echo "Runner already running (pid $(cat "$RESULTS/.runner.pid"))" >&2
  exit 1
fi
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
cd "$REPO"
nohup env -i HOME="$HOME" USER="$USER" LOGNAME="$USER" SHELL=/bin/zsh LANG=en_US.UTF-8 \
  TMPDIR="${TMPDIR:-/tmp}" \
  PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  /usr/bin/perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV or die "exec: $!"' -- \
  /usr/bin/caffeinate -i "$UV" run --project "$REPO/pipeline" python \
  "$REPO/research/harness/runner.py" "$PHASE" --finalize \
  >> "$RESULTS/$PHASE.nohup.out" 2>&1 < /dev/null &
echo $! > "$RESULTS/.runner.pid"
echo "Started $PHASE (pid $!). Progress: tail -f research/results/$PHASE.log"

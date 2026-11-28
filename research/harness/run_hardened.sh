#!/bin/bash
# Measurement after the fixes, unattended, one phase after another:
#   research/harness/run_hardened.sh
#
# 1. waits until a runner that is still going (research/results/.runner.pid) has finished,
# 2. hardened        level 1 on claude-opus-5-5, effort high (as the baseline),
# 3. hardened_haiku  level 1 on claude-haiku-5-5, effort xhigh (what the baseline Haiku run got
#                    from the user's settings: no per-model value for Haiku, global effortLevel
#                    xhigh; the hardened pipeline ignores those settings, so it is passed),
# 4. capabilities.py hardened (K1–K4, Obsidian included).
#
# The pipeline under test is a worktree of the `hardened` tag (~/mb-research/wt-hardened), so later
# edits in this checkout cannot change what is measured. Same isolation as run_unattended.sh: clean
# environment (env -i), new session, caffeinate. Each phase is resumable; re-running this script
# continues. Results are committed by hand afterwards (--no-commit).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
RESULTS="$REPO/research/results"
WORKTREE="${HARDENED_WORKTREE:-$HOME/mb-research/wt-hardened}"
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ ! -d "$WORKTREE/pipeline" ]; then
  echo "Missing worktree: git worktree add --detach $WORKTREE hardened" >&2
  exit 1
fi
WAIT_PID=""
if [ -f "$RESULTS/.runner.pid" ] && kill -0 "$(cat "$RESULTS/.runner.pid")" 2>/dev/null; then
  WAIT_PID="$(cat "$RESULTS/.runner.pid")"
fi
SEQUENCE=$(cat <<EOF
set -e
while [ -n "$WAIT_PID" ] && kill -0 "$WAIT_PID" 2>/dev/null; do sleep 60; done
cd "$REPO"
"$UV" run --frozen --project "$WORKTREE/pipeline" python research/harness/runner.py hardened \
  --levels 1 --model claude-opus-5-5 --effort high --finalize --no-commit --no-obsidian
"$UV" run --frozen --project "$WORKTREE/pipeline" python research/harness/runner.py hardened_haiku \
  --levels 1 --model claude-haiku-5-5 --effort xhigh --finalize --no-commit --no-obsidian
"$UV" run --frozen --project "$WORKTREE/pipeline" python research/harness/capabilities.py hardened
"$UV" run --frozen --project "$REPO/pipeline" python research/harness/compare.py
echo "hardened sequence done"
EOF
)
cd "$REPO"
nohup env -i HOME="$HOME" USER="$USER" LOGNAME="$USER" SHELL=/bin/zsh LANG=en_US.UTF-8 \
  TMPDIR="${TMPDIR:-/tmp}" \
  PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  /usr/bin/perl -MPOSIX -e 'POSIX::setsid(); exec @ARGV or die "exec: $!"' -- \
  /usr/bin/caffeinate -i /bin/bash -c "$SEQUENCE" \
  >> "$RESULTS/hardened.nohup.out" 2>&1 < /dev/null &
echo $! > "$RESULTS/.hardened.pid"
echo "Started (pid $!)${WAIT_PID:+, waits for runner $WAIT_PID first}. Progress: tail -f research/results/hardened.log"

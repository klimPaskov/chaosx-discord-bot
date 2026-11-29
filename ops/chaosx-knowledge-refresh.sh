#!/usr/bin/env bash
# ChaosX knowledge refresh (micro host has no cron; run by systemd timers).
#   chaosx-knowledge-refresh.timer  nightly: mod mirror (text only, LFS smudge off), vault and tooling repos;
#                                   full index rebuild only when the mod or the vault changed.
#   chaosx-tooling-pull.timer       hourly, TOOLING_ONLY=1: tooling repos only, never a rebuild. The bot notices a
#                                   tooling repo's new revision itself and re-indexes just that root, in short
#                                   batches (Knowledge._refresh_changed_tooling), so docs such as the kit's 3D pages
#                                   stay current within the hour without a 25-minute rebuild on the 1 GB host.
# FORCE_REBUILD=1 forces the full rebuild. Log: /home/ubuntu/chaosx/knowledge-refresh.log
set -uo pipefail
BASE=/home/ubuntu/chaosx
BOT=$BASE/chaosx-discord-bot
LOG=$BASE/knowledge-refresh.log
exec >>"$LOG" 2>&1
mode=full; [ "${TOOLING_ONLY:-0}" = 1 ] && mode=tooling
[ "$mode" = full ] && echo "=== $(date -u +%FT%TZ) refresh start ($mode)"
corpus_changed=0
tooling_changed=0

pull() { # dir ref kind
  local dir=$1 ref=$2 kind=$3 before after
  cd "$dir" || { echo "missing $dir"; return; }
  before=$(git rev-parse HEAD)
  if ! GIT_LFS_SKIP_SMUDGE=1 timeout 600 git fetch -q origin "$ref"; then echo "$(date -u +%FT%TZ) fetch failed: $dir"; return; fi
  after=$(git rev-parse "origin/$ref")
  if [ "$before" != "$after" ]; then
    if GIT_LFS_SKIP_SMUDGE=1 git -c core.hooksPath=/dev/null reset -q --hard "origin/$ref"; then
      echo "$(date -u +%FT%TZ) updated $dir ${before:0:9} -> ${after:0:9}"
      if [ "$kind" = corpus ]; then corpus_changed=1; else tooling_changed=1; fi
    else
      echo "$(date -u +%FT%TZ) reset failed: $dir"
    fi
  fi
}

if [ "$mode" = full ]; then
  pull "$BASE/mod/current" master corpus
  pull "$BASE/chaos-redux-vault" "$(git -C "$BASE/chaos-redux-vault" rev-parse --abbrev-ref HEAD)" corpus
fi
for repo in "$BASE"/tooling-repos/*/; do
  pull "${repo%/}" "$(git -C "$repo" rev-parse --abbrev-ref HEAD)" tooling
done

if [ "$mode" = tooling ]; then
  exit 0  # quiet when nothing changed; the bot re-indexes a changed tooling root itself
fi
if [ "$corpus_changed" = 1 ] || [ "${FORCE_REBUILD:-0}" = 1 ]; then
  echo "rebuilding index"
  cd "$BOT" && PYTHONPATH=src nice -n 15 timeout 5400 .venv/bin/python scripts/rebuild_index.py | tail -2
elif [ "$tooling_changed" = 1 ]; then
  echo "tooling only: the bot re-indexes the changed roots itself"
else
  echo "nothing changed"
fi
echo "=== $(date -u +%FT%TZ) refresh done"

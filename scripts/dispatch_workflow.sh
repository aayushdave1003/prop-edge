#!/bin/bash
# Pinger half of the scheduling fix (docs/SCHEDULING.md): GitHub's own cron
# drifts 4-21h on this repo and starved 8 of 18 slates in Dec 2026, so the
# workflows treat workflow_dispatch as their PRIMARY trigger. This script is
# what any pinger (Mac launchd today, cron-job.org once a PAT exists) calls.
# Requires an authenticated gh (keyring) on the machine running it.
set -u
WF="${1:?usage: dispatch_workflow.sh <workflow-file.yml>}"
GH="$(command -v gh || echo /opt/homebrew/bin/gh)"
for attempt in 1 2 3; do
  if "$GH" workflow run "$WF" -R aayushdave1003/prop-edge; then
    echo "$(date -u +%FT%TZ) dispatched $WF (attempt $attempt)"
    exit 0
  fi
  sleep 30
done
echo "$(date -u +%FT%TZ) FAILED to dispatch $WF after 3 attempts" >&2
exit 1

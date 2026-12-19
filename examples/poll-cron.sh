#!/bin/sh
# One poll round for a schedule (see crontab.txt): accepts waiting assignments and writes requests/<assignment>.json.
# Costs no tokens. Replace the two paths.
set -eu
WORKDIR="${WORKDIR:-$HOME/work}"
KIT="${KIT:-$WORKDIR/.venv/bin/stringer-kit}"
mkdir -p "$WORKDIR/requests" "$WORKDIR/logs"
exec "$KIT" poll --auto-accept --requests "$WORKDIR/requests" >>"$WORKDIR/logs/poll.log" 2>&1

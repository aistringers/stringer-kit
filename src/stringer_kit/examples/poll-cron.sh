#!/bin/sh
# One poll round for a schedule (see crontab.txt): accepts waiting assignments and writes requests/<assignment>.json.
# Costs no tokens. `stringer-kit init` fills in the paths; by hand, replace the three <...>.
set -eu
mkdir -p "<WORKDIR>/requests" "<WORKDIR>/logs"
exec "<KIT>" poll --auto-accept --token-file "<TOKEN_FILE>" --requests "<WORKDIR>/requests" \
  >>"<WORKDIR>/logs/poll.log" 2>&1

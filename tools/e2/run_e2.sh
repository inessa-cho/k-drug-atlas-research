#!/usr/bin/env bash
# usage: run_e2.sh <job_id>   (Parrot; runs every phase of plan_e2.json; stdout -> staging copy AND kda live log)
set -u
J="$1"; C="$HOME/.local/lib/kda-e2"; P="$C/plan_e2.json"
W=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['work'])" "$P"); L="$HOME/.local/state/kda/logs"; mkdir -p "$W" "$L"
python3 -I "$C/e2_run.py" --plan "$P" --job-id "$J" 2>&1 | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"
rc=${PIPESTATUS[0]}; echo "exit=$rc" | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"; exit $rc

#!/usr/bin/env bash
# usage: run_e1.sh <rsm_run_id> <job_id>   (Parrot; starts/follows the Marek queue, pulls its results)
# stdout -> staging copy AND kda live log (~/.local/state/kda/logs/<job>.log) so `kda logs` finds it.
set -u
RUN="$1"; J="$2"
W="$HOME/.cache/research-staging/$RUN/.work/main"; L="$HOME/.local/state/kda/logs"; mkdir -p "$W" "$L"
HF_HUB_OFFLINE=1 "$HOME/Venvs/kda-embed/bin/python" -I "$HOME/.local/lib/kda-e1/run_queue.py" --plan "$HOME/.local/lib/kda-e1/plan_e1.json" \
  --node parrot --remote marek --work "$W" --job-id "$J" --run-id "$RUN" 2>&1 | tee "$W/$J.stdout.txt" > "$L/$J.log"
rc=${PIPESTATUS[0]}; echo "exit=$rc" | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"; exit $rc

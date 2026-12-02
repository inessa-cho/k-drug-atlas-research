#!/usr/bin/env bash
# usage: run_h4.sh <rsm_run_id> <job_id> <n5_run_dir> <tok_dir> <code_sha> [threads] [extra build args...]
# Writes to <rsm staging>/<run>/.work/<job_id> (never /tmp: Parrot /tmp is tmpfs without swap).
# stdout goes to the staging copy AND to the kda live log (~/.local/state/kda/logs/<job>.log) so `kda logs` finds it.
set -u
RUN="$1"; J="$2"; N5="$3"; TOK="$4"; SHA="$5"; TH="${6:-4}"; shift 6 2>/dev/null || shift $#
W="$HOME/.cache/research-staging/$RUN/.work"; L="$HOME/.local/state/kda/logs"; mkdir -p "$W" "$L"
( while sleep 5; do ps -eo pid=,ppid=,rss=,pcpu=,etime=,args= | grep build_h4 | grep -- "$J " | sed "s/^/$(date -u +%T) /"; done ) > "$W/$J.resources.txt" 2>&1 &
S=$!
RAYON_NUM_THREADS="$TH" HF_HUB_OFFLINE=1 nice -n 10 "$HOME/Venvs/kda-tok/bin/python" -I "$HOME/.local/lib/kda-h4/build_h4.py" \
  --n5 "$N5" --tok "$TOK" --sources "$HOME/.local/lib/kda-h4/tokenizer_sources.json" --out "$W/$J" --job-id "$J" --code-sha "$SHA" "$@" \
  2>&1 | tee "$W/$J.stdout.txt" > "$L/$J.log"
rc=${PIPESTATUS[0]}; kill $S 2>/dev/null; echo "exit=$rc" | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"; exit $rc

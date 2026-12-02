#!/usr/bin/env bash
# usage: run_n5.sh <rsm_run_id> <job_id> <n1_run_dir> <n3_run_dir> <code_sha> [workers]
# Writes to <rsm staging>/<run>/.work/<job_id> (never /tmp: Parrot /tmp is tmpfs without swap).
set -u
RUN="$1"; J="$2"; N1="$3"; N3="$4"; SHA="$5"; WK="${6:-4}"
W="$HOME/.cache/research-staging/$RUN/.work"; mkdir -p "$W"; export SQLITE_TMPDIR="$W"
( while sleep 5; do ps -o pid=,ppid=,rss=,pcpu=,etime=,args= -C python3 | grep build_n5 | grep -- "$J " | sed "s/^/$(date -u +%T) /"; done ) > "$W/$J.resources.txt" 2>&1 &
S=$!
nice -n 10 python3 -I "$HOME/.local/lib/kda-n5/build_n5.py" --n1 "$N1" --n3 "$N3" --out "$W/$J" --job-id "$J" --code-sha "$SHA" \
  --workers "$WK" > "$W/$J.stdout.txt" 2>&1
rc=$?; kill $S 2>/dev/null; echo "exit=$rc" >> "$W/$J.stdout.txt"; exit $rc

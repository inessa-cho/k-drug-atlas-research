#!/usr/bin/env bash
# usage: run_n4.sh <rsm_run_id> <job_id> <n1_run_dir> <n2_run_dir> <n3_run_dir> <code_sha> [max_parts]
# Writes to <rsm staging>/<run>/.work/<job_id> (never /tmp: Parrot /tmp is tmpfs without swap).
set -u
RUN="$1"; J="$2"; N1="$3"; N2="$4"; N3="$5"; SHA="$6"; MP="${7:-}"
W="$HOME/.cache/research-staging/$RUN/.work"; mkdir -p "$W"; export SQLITE_TMPDIR="$W"
( while sleep 5; do ps -o pid=,rss=,pcpu=,etime=,args= -C python3 | grep build_n4 | grep -- "$J " | sed "s/^/$(date -u +%T) /"; done ) > "$W/$J.resources.txt" 2>&1 &
S=$!
nice -n 10 python3 -I "$HOME/.local/lib/kda-n4/build_n4.py" --n1 "$N1" --n2 "$N2" --n3 "$N3" --out "$W/$J" --job-id "$J" \
  --code-sha "$SHA" ${MP:+--max-parts "$MP"} > "$W/$J.stdout.txt" 2>&1
rc=$?; kill $S 2>/dev/null; echo "exit=$rc" >> "$W/$J.stdout.txt"; exit $rc

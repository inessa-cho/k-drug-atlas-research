#!/usr/bin/env bash
# usage: run_e3.sh <rsm_run_id> <job_id> <code_commit>   (Parrot; E3 data (e3-v2: --v2 wording) from the FINAL source runs, one kda job)
# stdout -> staging copy AND kda live log (~/.local/state/kda/logs/<job>.log)
set -u
RUN="$1"; J="$2"; COMMIT="$3"; C="$HOME/.local/lib/kda-e3"; ROOT="$HOME/research/k-drug-atlas"
W="$HOME/.cache/research-staging/$RUN/.work"; L="$HOME/.local/state/kda/logs"; mkdir -p "$W" "$L"
job() { python3 -I -c "import sys; sys.path.insert(0, '$HOME/.local/lib/kda'); import kda_state as k; j=k.Job('$J', kind='e3-data', run_id='$RUN', heartbeat_s=60); $1"; }
{
  job "j.start(total=2, unit='steps', summary='E3 draft data (queries, qrels, sub-corpus)')"
  echo "$(date +%T) queries"; python3 -I "$C/e3_queries.py" --root "$ROOT" --out "$W/queries" --v2 || { job "j.fail(exc_type='QueriesFailed', code='queries', summary='e3_queries failed')"; exit 1; }
  job "j.progress(done=1, stage='build')"
  echo "$(date +%T) build"; python3 -I "$C/e3_build.py" --root "$ROOT" --queries "$W/queries" --gold-drafts "$C/gold_drafts_v1.tsv" \
      --out "$W/data" --review-md "$W/E3_GOLD_REVIEW.md" --code-commit "$COMMIT"
  rc=$?
  if [ $rc -eq 0 ]; then job "j.finish(result={'ok': True}, summary='E3 draft data built, checks ok')"; else job "j.fail(exc_type='BuildFailed', code='build', summary='e3_build failed or checks failed')"; fi
  echo "exit=$rc"; exit $rc
} 2>&1 | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"
exit ${PIPESTATUS[0]}

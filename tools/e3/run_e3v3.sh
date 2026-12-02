#!/usr/bin/env bash
# usage: run_e3v3.sh <rsm_run_id> <job_id> <code_commit>   (Parrot; e3-v3 V0 from the FINAL sources + the e3-v2 rsm run, one kda job)
set -u
RUN="$1"; J="$2"; COMMIT="$3"; C="$HOME/.local/lib/kda-e3"; ROOT="$HOME/research/k-drug-atlas"
V2="$ROOT/k-drug-atlas-20261129-e3-data-draft-02/shard-0001/data"
W="$HOME/.cache/research-staging/$RUN/.work"; L="$HOME/.local/state/kda/logs"; mkdir -p "$W" "$L"
{
  python3 -I -c "import sys; sys.path.insert(0, '$HOME/.local/lib/kda'); import kda_state as k; k.Job('$J', kind='e3-data', run_id='$RUN', heartbeat_s=60).start(total=1, unit='steps', summary='E3 v3 V0 (deterministic validation, judge queue, sentinels)')"
  echo "$(date +%T) e3_v3"; python3 -I "$C/e3_v3.py" --root "$ROOT" --v2 "$V2" --out "$W/data" --code-commit "$COMMIT"; rc=$?
  python3 -I -c "import sys; sys.path.insert(0, '$HOME/.local/lib/kda'); import kda_state as k; j=k.Job('$J', kind='e3-data', run_id='$RUN', heartbeat_s=60); j.finish(result={'ok': True}, summary='E3 v3 V0 built, checks ok') if $rc == 0 else j.fail(exc_type='BuildFailed', code='build', summary='e3_v3 failed or checks failed')"
  echo "exit=$rc"; exit $rc
} 2>&1 | tee -a "$W/$J.stdout.txt" >> "$L/$J.log"
exit ${PIPESTATUS[0]}

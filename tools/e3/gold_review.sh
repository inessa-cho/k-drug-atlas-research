#!/usr/bin/env bash
# Review UIs.
#   Mac (default):   tools/e3/gold_review.sh            -> full relevance review of the e3-v2 bundle (kept as is)
#   Mac, light:      tools/e3/gold_review.sh light      -> e3-v3 non-expert review (naturalness, realism, errors)
#   Mac, after C1:   tools/e3/gold_review.sh c1         -> light review + 30 judgment-audit items (separate state dir)
#   Parrot (for Pinkbook): ~/.local/lib/kda-e3/gold_review.sh parrot | parrot-light | parrot-c1
#        then on Pinkbook:  ssh -N -L 8765:127.0.0.1:8765 kda-head   and open the printed URL there
# The server binds 127.0.0.1 only. The bundle is read-only; reviews go to <review dir>/state (reviews_state.json +
# reviews_log.jsonl). Export from the page (JSON / JSONL). Ctrl-C stops the server; every change is already saved.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MODE="${1:-mac}"; PORT="${PORT:-8765}"
case "$MODE" in
    light|parrot-light) RUN="${KDA_E3_RUN:-k-drug-atlas-20261129-e3-data-draft-03}"; BN=light_review_bundle.json; UI=light ;;
    c1|parrot-c1)       RUN="${KDA_E3_RUN:-k-drug-atlas-20261130-e3-judge-main-01}"; BN=light_review_bundle.json; UI=light
                        SUFFIX="-c1" ;;
    *)                  RUN="${KDA_E3_RUN:-k-drug-atlas-20261129-e3-data-draft-02}"; BN=gold_review_bundle.json; UI=gold ;;
esac
SRC="research/k-drug-atlas/$RUN/shard-0001"
if [ "$MODE" = "parrot" ] || [ "$MODE" = "parrot-light" ] || [ "$MODE" = "parrot-c1" ]; then
    D="${KDA_REVIEW_DIR:-$HOME/.local/state/kda-gold-review${SUFFIX:-}}"; mkdir -p "$D/state"
    B="$HOME/$SRC/data/$BN"
    # KDA_REVIEW_ALLOW_HOST=<exact name>: also accept that Host (e.g. Tailscale serve, tailnet only)
    exec python3 -I "$HERE/review_server.py" --ui "$UI" --bundle "$B" --state-dir "$D/state" --port "$PORT" \
        ${KDA_REVIEW_ALLOW_HOST:+--allow-host "$KDA_REVIEW_ALLOW_HOST"}
fi
D="${KDA_REVIEW_DIR:-$HOME/kda-gold-review${SUFFIX:-}}"; mkdir -p "$D/bundle" "$D/state"
B="$D/bundle/$BN"
if [ ! -f "$B" ]; then
    echo "fetching bundle from Parrot ($RUN)"
    scp -q -o BatchMode=yes "${KDA_SSH_PARROT:-user@parrot}:$SRC/data/$BN" "$B.part"
    want=$(ssh -n -o BatchMode=yes "${KDA_SSH_PARROT:-user@parrot}" "grep '  data/$BN\$' ~/$SRC/MANIFEST.sha256 | cut -d' ' -f1")
    got=$(shasum -a 256 "$B.part" | cut -d' ' -f1)
    [ -n "$want" ] && [ "$want" = "$got" ] || { echo "bundle sha256 mismatch ($got != $want)"; rm -f "$B.part"; exit 1; }
    mv "$B.part" "$B"; chmod a-w "$B"; echo "bundle verified $got"
fi
exec python3 -I "$HERE/review_server.py" --ui "$UI" --bundle "$B" --state-dir "$D/state" --port "$PORT" $([ -n "${NO_OPEN:-}" ] || echo --open)

#!/usr/bin/env python3
"""H4: fetch pinned tokenizer/config files into HF_HOME (Marek model-cache) and verify them.

  HF_HOME=~/research-scratch/model-cache ~/Venvs/kda-hf/bin/python -I fetch_tokenizers.py tokenizer_sources.json [--verify-only]
      [--manifest MANIFEST-e1.json]     (E1 reuses this for tools/e1/model_sources.json, weights included)

Only the files listed in tokenizer_sources.json are requested, each at its pinned commit revision
(no weights, no *.py, no token). Every file is checked against the Hugging Face metadata recorded in
the sources file: sha256 for LFS files, git blob sha1 for small git files, and the size.
Writes MANIFEST-h4.json next to the hub cache and prints a JSON summary. Exit 1 on any mismatch.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def check(path: str, f: dict) -> dict:
    size = os.path.getsize(path)
    h = hashlib.sha256()
    g = hashlib.sha1(b"blob %d\0" % size) if "sha256" not in f else None
    with open(path, "rb") as fh:   # streamed: weight files are >1GB
        for b in iter(lambda: fh.read(1 << 22), b""):
            h.update(b)
            if g:
                g.update(b)
    r = {"file": f["file"], "size": size, "sha256": h.hexdigest(), "ok": size == f["size"]}
    if "sha256" in f:
        r["ok"] &= r["sha256"] == f["sha256"]
    else:
        r["git_blob_sha1"] = g.hexdigest()
        r["ok"] &= r["git_blob_sha1"] == f["git_blob_sha1"]
    return r


def main() -> int:
    src = json.load(open(sys.argv[1]))
    verify_only = "--verify-only" in sys.argv
    manifest = sys.argv[sys.argv.index("--manifest") + 1] if "--manifest" in sys.argv else "MANIFEST-h4.json"
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    if verify_only:
        os.environ["HF_HUB_OFFLINE"] = "1"
    from huggingface_hub import hf_hub_download, __version__ as hub_version

    out = {"hf_home": os.environ.get("HF_HOME"), "huggingface_hub": hub_version, "verify_only": verify_only,
           "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "models": []}
    bad = 0
    for m in src["models"]:
        rec = {"key": m["key"], "repo": m["repo"], "revision": m["revision"], "license": m["license"], "files": []}
        for f in m["files"]:
            p = hf_hub_download(m["repo"], f["file"], revision=m["revision"], local_files_only=verify_only)
            r = check(p, f)
            r["snapshot_path"] = p
            bad += not r["ok"]
            rec["files"].append(r)
        rec["snapshot_dir"] = os.path.dirname(rec["files"][0]["snapshot_path"])
        out["models"].append(rec)
    out["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    out["mismatches"] = bad
    out["total_bytes"] = sum(r["size"] for m in out["models"] for r in m["files"])
    if not verify_only and os.environ.get("HF_HOME"):
        with open(os.path.join(os.environ["HF_HOME"], manifest), "w") as fh:
            json.dump(out, fh, indent=1)
    print(json.dumps(out, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

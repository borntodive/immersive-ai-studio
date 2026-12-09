"""Bake the audio worker's model weights at the revisions pinned in models.json (image build only).

    python fetch_models.py models.json <name>   # download one model into its "path"
    python fetch_models.py models.json --check  # every pin exists on the Hub (metadata only, free)

Public repos only: no token is read or needed. Runs with the TTS env's python (huggingface_hub).
"""
from __future__ import annotations

import fnmatch
import json
import shutil
import sys
from pathlib import Path

WEIGHTS = (".safetensors", ".bin")


def _files(api, m: dict) -> list[str]:
    info = api.model_info(m["repo"], revision=m["revision"], files_metadata=False)
    names = [s.rfilename for s in info.siblings]
    pats = m.get("allow_patterns")
    return [n for n in names if not pats or any(fnmatch.fnmatch(n, p) for p in pats)]


def check(manifest: dict) -> None:
    from huggingface_hub import HfApi
    api = HfApi()
    for name, m in manifest["models"].items():
        files = _files(api, m)
        weights = [f for f in files if f.endswith(WEIGHTS)]
        if not weights:
            raise SystemExit(f"{name}: no weights in {m['repo']}@{m['revision']} matching {m.get('allow_patterns')}")
        print(f"{name}: {m['repo']}@{m['revision'][:12]} ok ({len(files)} files, {len(weights)} weight files)")


def fetch(manifest: dict, name: str) -> None:
    from huggingface_hub import snapshot_download
    m = manifest["models"][name]
    dest = Path(m["path"])
    snapshot_download(m["repo"], revision=m["revision"], local_dir=dest, allow_patterns=m.get("allow_patterns"),
                      token=False)
    shutil.rmtree(dest / ".cache", ignore_errors=True)  # download bookkeeping, not needed at run time
    weights = [p for p in dest.rglob("*") if p.suffix in WEIGHTS]
    if not weights:
        raise SystemExit(f"{name}: no weights downloaded into {dest}")
    size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    print(f"{name}: {m['repo']}@{m['revision'][:12]} -> {dest} ({size / 1e9:.2f} GB)")


if __name__ == "__main__":
    manifest = json.loads(Path(sys.argv[1]).read_text())
    if sys.argv[2] == "--check":
        check(manifest)
    else:
        fetch(manifest, sys.argv[2])

"""The worker-freshness list must cover every module the GPU worker imports."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_code_paths_cover_worker_imports():
    listed = [ln.strip() for ln in (ROOT / ".github/worker-code-paths.txt").read_text().splitlines()
              if ln.strip() and not ln.startswith("#")]
    out = subprocess.run([sys.executable, "-c", (
        "import sys, immersive_studio.workers.runpod_handler as h\n"
        "print('\\n'.join(m.__file__ for n, m in sys.modules.items() "
        "if n.startswith('immersive_studio') and getattr(m, '__file__', None)))")],
        capture_output=True, text=True, check=True, cwd=ROOT).stdout.split()
    for f in out:
        rel = Path(f).resolve().relative_to(ROOT).as_posix()
        assert any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in listed), rel

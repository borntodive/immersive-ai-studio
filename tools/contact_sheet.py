"""Build a JPEG contact sheet of rendered frames (used by CI to review Blender output)."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image


def main(root: str, out: str, tile_h: int = 120, max_tiles: int = 48) -> None:
    files = sorted(Path(root).rglob("*.png"))
    if len(files) > max_tiles:  # evenly sampled, always keeping first and last
        step = (len(files) - 1) / (max_tiles - 1)
        files = [files[round(i * step)] for i in range(max_tiles)]
    tiles = []
    for f in files:
        im = Image.open(f).convert("RGB")
        tiles.append(im.resize((max(1, im.width * tile_h // im.height), tile_h)))
    if not tiles:
        raise SystemExit("no frames")
    cols = 4
    rows = -(-len(tiles) // cols)
    w = max(t.width for t in tiles)
    sheet = Image.new("RGB", (w * cols, tile_h * rows))
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * w, (i // cols) * tile_h))
    sheet.save(out, quality=80)
    print("\n".join(str(f.relative_to(root)) for f in files))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], *(int(x) for x in sys.argv[3:5]))

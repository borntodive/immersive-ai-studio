"""Side-by-side sheet: rows = renderer (blender, preview), columns = procedural | textured, per frame."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw


def main(root: str, out: str) -> None:
    rootp = Path(root)
    rows = []
    for renderer in ("blender", "preview"):
        for frame in sorted({p.name for p in (rootp / f"{renderer}-textured" / "mono").glob("*.png")}):
            pair = [rootp / f"{renderer}-{look}" / "mono" / frame for look in ("procedural", "textured")]
            if all(p.exists() for p in pair):
                rows.append((f"{renderer} {frame}", [Image.open(p).convert("RGB") for p in pair]))
    if not rows:
        raise SystemExit("no frames")
    w, h = rows[0][1][0].size
    sheet = Image.new("RGB", (2 * w, len(rows) * h))
    draw = ImageDraw.Draw(sheet)
    for i, (label, (a, b)) in enumerate(rows):
        sheet.paste(a, (0, i * h))
        sheet.paste(b, (w, i * h))
        draw.text((6, i * h + 4), f"{label}  procedural", fill=(255, 255, 0))
        draw.text((w + 6, i * h + 4), "textured (reference maps)", fill=(255, 255, 0))
    sheet.save(out, quality=88)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

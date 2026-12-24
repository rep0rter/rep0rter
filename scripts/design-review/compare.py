#!/usr/bin/env python3
"""Pair two capture folders into one before/after sheet per state.

  python scripts/design-review/compare.py --before DIR --after DIR --out docs/design-review/NAME

Top row: 2560 desktop, before then after. Bottom row: 390 phone, then 820 tablet
when both folders have it. The 1:1 originals are never modified.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from package import _font

GAP, LABEL = 20, 40


def scaled(path: Path, width: int) -> Image.Image:
    with Image.open(path) as image:
        return image.convert("RGB").resize((width, round(image.height * width / image.width)), Image.LANCZOS)


def sheet(before: Path, after: Path, state: str, out: Path) -> tuple[str, float]:
    rows, changed = [], 0.0
    for sizes in (((("desktop"), 1180),), (("mobile", 390), ("tablet", 586))):
        row = []
        for size, width in sizes:
            pair = [folder / f"{state}--{size}.png" for folder in (before, after)]
            if not all(path.exists() for path in pair):
                continue
            images = [scaled(path, width) for path in pair]
            difference = ImageChops.difference(*images).convert("L").point(lambda value: 255 if value > 24 else 0)
            changed = max(changed, difference.histogram()[255] / (images[0].width * images[0].height))
            row += [(f"{label} · {size}", image) for label, image in zip(("Before", "After"), images)]
        if row:
            rows.append(row)
    if not rows:
        return state, -1
    width = max(sum(image.width + GAP for _, image in row) for row in rows) + GAP
    height = sum(max(image.height for _, image in row) + LABEL + GAP for row in rows)
    canvas = Image.new("RGB", (width, height), "#6f7781")
    draw, top = ImageDraw.Draw(canvas), 0
    for row in rows:
        left = GAP
        for label, image in row:
            draw.text((left, top + 8), label, fill="white", font=_font(20))
            canvas.paste(image, (left, top + LABEL))
            left += image.width + GAP
        top += max(image.height for _, image in row) + LABEL + GAP
    canvas.save(out / f"{state}.webp", quality=80, method=4)
    return state, changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    states = sorted({path.name.rsplit("--", 1)[0] for path in args.after.glob("*--*.png")})
    with ThreadPoolExecutor(3) as pool:
        for state, changed in pool.map(lambda state: sheet(args.before, args.after, state, args.out), states):
            print(f"{state}\t{changed:.1%}" if changed >= 0 else f"{state}\tno matching captures")


if __name__ == "__main__":
    main()

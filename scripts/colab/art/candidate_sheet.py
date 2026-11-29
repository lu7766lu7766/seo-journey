#!/usr/bin/env python3
"""淘汰候選比較板：每個候選一格（臉部 2×，標上眼部身分指標與虹膜 ΔE），第一格固定是 normal。給審查頁的「落選候選」用。

  arch -arm64 /usr/bin/python3 scripts/colab/art/candidate_sheet.py --spec specs/kuro.json --out sheet.png --title "shock 候選" 標籤=路徑 標籤=路徑 ...
"""
import argparse
import os
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import IrisSpec, eye_identity, flat_on, load_spec, measure_iris_delta_e  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--spec", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--title", default="")
ap.add_argument("--cols", type=int, default=4)
ap.add_argument("items", nargs="+")
a = ap.parse_args()


def cjk_font(size=13):
    for p in ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/STHeiti Medium.ttc",
              "/System/Library/Fonts/PingFang.ttc", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


FONT = cjk_font()
spec = load_spec(a.spec)
iris = IrisSpec(spec["iris"])
zb = tuple(spec["face_zoom"])
normal = Image.open(spec["bases"]["normal"]).convert("RGBA")
tiles = []
for label, path in [("normal（基準）", spec["bases"]["normal"])] + [i.split("=", 1) for i in a.items]:
    im = Image.open(path).convert("RGBA")
    t = flat_on(im).crop(zb)
    t = t.resize((int(t.width * 1.6), int(t.height * 1.6)), Image.LANCZOS)
    cap = label
    if path != spec["bases"]["normal"]:
        idt, de = eye_identity(im, normal, iris), measure_iris_delta_e(im, normal, iris)["dE"]
        cap += f"  ΔE {de:.1f} / SSIM {idt['ssim']:.2f} / 線重合 {idt['edge_f1']:.2f}"
    tile = Image.new("RGB", (t.width, t.height + 22), (20, 24, 34))
    tile.paste(t, (0, 22))
    ImageDraw.Draw(tile).text((6, 5), cap, fill=(255, 217, 102), font=FONT)
    tiles.append(tile)
w, h = tiles[0].size
rows = (len(tiles) + a.cols - 1) // a.cols
sheet = Image.new("RGB", (w * a.cols, h * rows), (12, 14, 20))
for i, t in enumerate(tiles):
    sheet.paste(t, ((i % a.cols) * w, (i // a.cols) * h))
sheet.save(a.out)
print("saved", a.out)

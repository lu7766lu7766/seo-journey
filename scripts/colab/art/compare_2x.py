#!/usr/bin/env python3
"""驗收數據＋2× 臉部並排圖：normal ｜ 舊圖 ｜ 新圖（每個表情一列）。

  arch -arm64 /usr/bin/python3 scripts/colab/art/compare_2x.py --spec specs/kuro.json --old-dir OLD --out-dir OUT \
      shock=public/art/kuro/shock.webp smug=public/art/kuro/smug.webp sad_candidate=/tmp/.../sad_candidate.webp:sad
（`:sad` 表示舊圖用 OLD/sad.webp，預設舊圖為 OLD/<表情>.webp）

輸出 OUT/compare_2x.png 與 OUT/stats.json（外框偏移 px、Alpha 差異像素、虹膜 ΔE、檔案大小、
眼部身分指標 identity_new／identity_old：以虹膜中心對齊後的 SSIM／線條重合度 edge_f1／線條粗細比 line_ratio）。
Alpha／外框是對照 normal（sad_candidate 另對照原 sad，因為它沿用 sad 的外框）。
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import IrisSpec, eye_identity, flat_on, ensure_dir, load_spec, measure_iris_delta_e, sprite_stats  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--spec", required=True)
ap.add_argument("--old-dir", required=True)
ap.add_argument("--out-dir", required=True)
ap.add_argument("--zone", action="append", default=[], help="表情=新圖拉伸區遮罩,normal對應區遮罩（warp_expr 輸出的 *_zone.png／*_zone_normal.png），量眉眼之間的模糊度")
ap.add_argument("--prev", action="append", default=[], help="表情=上一版圖片路徑（量模糊度時一併比較）")
ap.add_argument("items", nargs="+")
a = ap.parse_args()

spec = load_spec(a.spec)
iris = IrisSpec(spec["iris"])
zb = tuple(spec["face_zoom"])
zw, zh = (zb[2] - zb[0]) * 2, (zb[3] - zb[1]) * 2
normal = Image.open(spec["bases"]["normal"]).convert("RGBA")
ensure_dir(a.out_dir)


def face2x(im):
    return flat_on(im).crop(zb).resize((zw, zh), Image.LANCZOS)


from warp_expr import lap_var  # noqa: E402

zones = {z.split("=", 1)[0]: z.split("=", 1)[1].split(",") for z in a.zone}
prevs = dict(p.split("=", 1) for p in a.prev)
rows, stats = [], {}
for it in a.items:
    expr, rest = it.split("=", 1)
    new_path, _, old_name = rest.partition(":")
    old_name = old_name or expr
    new = Image.open(new_path).convert("RGBA")
    old = Image.open(os.path.join(a.old_dir, f"{old_name}.webp")).convert("RGBA")
    ref = old if expr.endswith("_candidate") else normal  # 候選沿用舊圖外框
    shift, adiff = sprite_stats(new, ref)
    de = measure_iris_delta_e(new, normal, iris)
    stats[expr] = {"shift_px": shift, "alpha_diff": adiff, "iris_dE": round(de["dE"], 2), "bytes": os.path.getsize(new_path),
                   "cand_lab": de.get("cand_lab"), "norm_lab": de.get("norm_lab"),
                   "identity_new": eye_identity(new, normal, iris), "identity_old": eye_identity(old, normal, iris)}
    if expr in zones:  # 眉眼之間拉伸區的模糊度：遮罩內亮度 Laplacian 變異數（越大越銳利），與 normal 同區比較
        zm, zn = (np.array(Image.open(q)) > 127 for q in zones[expr])
        lv = lap_var(np.array(new.convert("RGB")), zm)
        ln = lap_var(np.array(normal.convert("RGB")), zn)
        zs = {"new": round(lv), "normal": round(ln), "ratio": round(lv / ln, 2)}
        if expr in prevs:
            pv = lap_var(np.array(Image.open(prevs[expr]).convert("RGB")), zm)
            zs.update({"prev": round(pv), "prev_ratio": round(pv / ln, 2)})
        stats[expr]["zone_lapvar"] = zs
    rows.append((expr, face2x(normal), face2x(old), face2x(new), stats[expr]))
    print(expr, stats[expr])

row_h = zh + 34
sheet = Image.new("RGB", (zw * 3 + 32, len(rows) * row_h + 40), (16, 18, 26))
d = ImageDraw.Draw(sheet)
d.text((10, 10), "2x face: LEFT normal | MIDDLE old | RIGHT new", fill=(255, 255, 255))
for i, (expr, n2, o2, w2, st) in enumerate(rows):
    y = 40 + i * row_h
    d.text((10, y + 8), "REF normal (2x)", fill=(120, 225, 255))
    d.text((zw + 16, y + 8), f"OLD {expr}", fill=(255, 160, 120))
    ok = st["iris_dE"] < 8 and st["shift_px"] == 0
    d.text((2 * zw + 22, y + 8), f"NEW {expr} | iris dE={st['iris_dE']} | shift={st['shift_px']}px | alphaDiff={st['alpha_diff']}",
           fill=(120, 255, 160) if ok else (255, 160, 120))
    sheet.paste(n2, (10, y + 30))
    sheet.paste(o2, (zw + 16, y + 30))
    sheet.paste(w2, (2 * zw + 22, y + 30))
sheet.save(os.path.join(a.out_dir, "compare_2x.png"))
json.dump(stats, open(os.path.join(a.out_dir, "stats.json"), "w"), indent=1)
print("saved", os.path.join(a.out_dir, "compare_2x.png"))

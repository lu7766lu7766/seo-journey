#!/usr/bin/env python3
"""準備 Colab 重繪輸入：臉部裁切 1024×1024、各遮罩（送 SDXL 的 inpaint 遮罩＋合成回 600×1000 的 comp 遮罩）、遮罩預覽圖、prep.tar.gz。

用法（repo 根目錄）：
  arch -arm64 /usr/bin/python3 scripts/colab/art/prepare_inputs.py specs/kuro.json --out /tmp/seo-journey-art/kuro/work
輸出：
  <out>/prep/<base>_crop1024.png        基底臉部（也當 IP-Adapter 風格參考）
  <out>/prep/<mask>_mask1024.png        inpaint 遮罩（白＝重繪）
  <out>/masks/<mask>_comp600.png        合成遮罩（600×1000）
  <out>/masks/mask_preview.png          預覽（紅＝inpaint 遮罩、藍＝合成遮罩）
  <out>/prep.tar.gz                     上傳 VM 用
"""
import argparse
import json
import os
import sys
import tarfile

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import build_mask_600, ensure_dir, finalize_mask, load_spec  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--out", required=True)
    ap.add_argument("--masks", nargs="*", help="只處理指定遮罩（預設全部）")
    ap.add_argument("--round", help="把 spec['rounds'][round] 展開成 <out>/tasks_<round>.json")
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    spec = load_spec(a.spec if os.path.exists(a.spec) else os.path.join(here, a.spec))
    crop = tuple(spec["crop"])
    prep, masks_dir = ensure_dir(os.path.join(a.out, "prep")), ensure_dir(os.path.join(a.out, "masks"))

    bases = {}
    for name, path in spec["bases"].items():
        rgba = Image.open(path).convert("RGBA")
        flat = Image.alpha_composite(Image.new("RGBA", rgba.size, (220, 220, 220, 255)), rgba).convert("RGB")
        flat.crop(crop).resize((1024, 1024), Image.LANCZOS).save(os.path.join(prep, f"{name}_crop1024.png"))
        bases[name] = flat

    tiles = []
    for mname, m in spec["masks"].items():
        if a.masks and mname not in a.masks:
            continue
        raw, protect = build_mask_600(m)
        comp, inp = finalize_mask(raw, protect, crop, m.get("blur600", 2.5), m.get("blur1024", 8.0))
        comp.save(os.path.join(masks_dir, f"{mname}_comp600.png"))
        inp.save(os.path.join(prep, f"{mname}_mask1024.png"))
        base = bases[m["base"]].crop(crop).resize((360, 360), Image.LANCZOS).convert("RGBA")
        for tint, mask_img, x in (((255, 40, 70), inp.resize((360, 360), Image.LANCZOS), 0),
                                  ((20, 150, 255), comp.crop(crop).resize((360, 360), Image.LANCZOS), 370)):
            ov = np.zeros((360, 360, 4), dtype=np.uint8)
            ov[..., :3] = tint
            ov[..., 3] = (np.array(mask_img, dtype=np.float32) * 0.55).astype(np.uint8)
            vis = Image.alpha_composite(base, Image.fromarray(ov)).convert("RGB")
            if x == 0:
                pair = Image.new("RGB", (730, 390), (26, 30, 38))
            pair.paste(vis, (x, 26))
        ImageDraw.Draw(pair).text((8, 6), f"{mname} — RED: inpaint mask | BLUE: comp mask", fill=(235, 240, 255))
        tiles.append(pair)

    if tiles:
        sheet = Image.new("RGB", (730, len(tiles) * 394), (16, 18, 24))
        for i, t in enumerate(tiles):
            sheet.paste(t, (0, i * 394))
        sheet.save(os.path.join(masks_dir, "mask_preview.png"))

    tar = os.path.join(a.out, "prep.tar.gz")
    with tarfile.open(tar, "w:gz") as tf:
        tf.add(prep, arcname="prep")
    if a.round:
        tasks = []
        for g in spec["rounds"][a.round]:
            for st in g["strengths"]:
                for seed in g["seeds"]:
                    tasks.append({
                        "name": f"{g['expr']}__{g['mask']}__s{int(round(st * 100))}_seed{seed}",
                        "expr": g["expr"], "mask": g["mask"], "init": g["init"], "ip": g.get("ip"),
                        "ip_scale": g.get("ip_scale", 0.4), "guidance": g.get("guidance", 6.6), "steps": g.get("steps", 30),
                        "strength": st, "seed": seed, "prompt": g["prompt"], "neg": g["neg"],
                    })
        tp = os.path.join(a.out, f"tasks_{a.round}.json")
        json.dump(tasks, open(tp, "w"), ensure_ascii=False, indent=1)
        print(f"tasks ({len(tasks)}) -> {tp}")
    print(f"prep -> {prep}\nmasks -> {masks_dir}\ntar -> {tar}")


if __name__ == "__main__":
    main()

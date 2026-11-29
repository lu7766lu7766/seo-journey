#!/usr/bin/env python3
"""Colab 結果後處理（本機 CPU）。

  sheets  把每個候選貼回 600×1000 基底（comp 遮罩羽化）、做虹膜 LAB 色彩匹配，輸出 raw／tx PNG 與每個表情的 2× 臉部比較板
  pick    把選定的候選存成 final/<角色>_<表情>.png，並寫 sources.json（餵給 scripts/process-art.mjs）

  arch -arm64 /usr/bin/python3 scripts/colab/art/postprocess.py sheets --spec specs/kuro.json --work W --out-dir W/r1_out/art_out --round r1
  arch -arm64 /usr/bin/python3 scripts/colab/art/postprocess.py pick   --spec specs/kuro.json --work W --round r1 shock=<候選名> smug=<候選名> sad=<候選名>=>sad_candidate

輸出的 PNG 一律沿用「基底圖」的 Alpha（shock／smug 以 normal 為底 → 與 normal 的 Alpha 完全相同）。
"""
import argparse
import json
import os
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import (IrisSpec, apply_iris_lab_transfer, ensure_dir, load_spec,  # noqa: E402
                     measure_iris_delta_e, with_ellipses, zoom_tile)


def composite(base_rgba, cand_1024, comp_mask, crop):
    base_rgb = base_rgba.convert("RGB")
    patch = base_rgb.copy()
    patch.paste(cand_1024.convert("RGB").resize((crop[2] - crop[0], crop[3] - crop[1]), Image.LANCZOS), crop[:2])
    comp_rgb = Image.composite(patch, base_rgb, comp_mask)
    r, g, b = comp_rgb.split()
    return Image.merge("RGBA", (r, g, b, base_rgba.split()[3]))


def cmd_sheets(a, spec):
    crop = tuple(spec["crop"])
    iris = IrisSpec(spec["iris"])
    normal = Image.open(spec["bases"]["normal"]).convert("RGBA")
    bases = {k: Image.open(v).convert("RGBA") for k, v in spec["bases"].items()}
    sel = ensure_dir(os.path.join(a.work, f"selected_{a.round}"))
    sheets = ensure_dir(os.path.join(a.work, "sheets"))
    meta = json.load(open(os.path.join(a.out_dir, "meta.json")))
    comp_cache, grouped, report = {}, {}, {}
    for t in meta:
        src = os.path.join(a.out_dir, t["name"] + ".png")
        if not os.path.exists(src):
            continue
        if t["mask"] not in comp_cache:
            comp_cache[t["mask"]] = Image.open(os.path.join(a.work, "masks", f"{t['mask']}_comp600.png")).convert("L")
        base = bases[t["init"]]
        raw = composite(base, Image.open(src), comp_cache[t["mask"]], crop)
        tx = apply_iris_lab_transfer(raw, normal, iris)
        raw.save(os.path.join(sel, t["name"] + "__raw.png"))
        tx.save(os.path.join(sel, t["name"] + "__tx.png"))
        de_raw = measure_iris_delta_e(raw, normal, iris)["dE"]
        de_tx = measure_iris_delta_e(tx, normal, iris)["dE"]
        report[t["name"]] = {"raw_dE": de_raw, "tx_dE": de_tx}
        grouped.setdefault(t["expr"], []).append((t, de_raw, de_tx, os.path.join(sel, t["name"] + "__tx.png"),
                                                  os.path.join(sel, t["name"] + "__raw.png")))
    json.dump(report, open(os.path.join(sel, "de.json"), "w"), indent=1)
    zb = spec["face_zoom"]
    for expr, items in grouped.items():
        old = os.path.join(os.path.dirname(spec["bases"]["normal"]), f"{expr}.webp")
        for suffix, idx in (("tx", 3), ("raw", 4)):
            tiles = [zoom_tile(spec["bases"]["normal"], zb, "REF normal", (110, 225, 255), 400)]
            if os.path.exists(old):
                tiles.append(zoom_tile(old, zb, f"OLD {expr}", (255, 160, 120), 400))
            for it in items:
                t, d_raw, d_tx = it[0], it[1], it[2]
                d = d_tx if suffix == "tx" else d_raw
                tag = f"{t['name'].split('__', 1)[1]}"
                tiles.append(zoom_tile(it[idx], zb, f"{tag} dE={d:.1f}", (130, 255, 160) if d < 8 else (255, 190, 120), 400))
            cols = 5
            tw, th = tiles[0].width, tiles[0].height
            rows = (len(tiles) + cols - 1) // cols
            sheet = Image.new("RGB", (cols * (tw + 6) + 10, rows * (th + 6) + 40), (16, 18, 24))
            ImageDraw.Draw(sheet).text((8, 10), f"[{a.round}] {expr} ({suffix})", fill=(255, 255, 255))
            for i, tile in enumerate(tiles):
                r, c = divmod(i, cols)
                sheet.paste(tile, (8 + c * (tw + 6), 34 + r * (th + 6)))
            p = os.path.join(sheets, f"{a.round}_{expr}_{suffix}.png")
            sheet.save(p)
            print("saved", p)


def find_cand(work, name):
    """在 work/ 底下所有 *_out/art_out 目錄找候選 PNG。"""
    import glob
    hits = glob.glob(os.path.join(work, "*_out", "art_out", name + ".png"))
    if not hits:
        raise FileNotFoundError(name)
    return hits[0]


def cmd_combine(a, spec):
    """分區合成：--base normal，依序把「候選@遮罩」貼上（遮罩彼此不重疊時各取最佳候選）。
    parts 格式：<候選名>@<遮罩名>；--ellipse 指定手動虹膜橢圓 'cx,cy,rx,ry;cx,cy,rx,ry'（與 spec.iris.windows 同順序）。
    輸出 work/combined/<name>.png（RGBA，沿用基底 Alpha，已做虹膜 LAB 匹配）並印出 ΔE。"""
    crop = tuple(spec["crop"])
    iris = IrisSpec(spec["iris"])
    normal = Image.open(spec["bases"]["normal"]).convert("RGBA")
    cur = Image.open(spec["bases"][a.base]).convert("RGBA")
    for part in a.picks:
        cand, mask = part.split("@")
        comp = Image.open(os.path.join(a.work, "masks", f"{mask}_comp600.png")).convert("L")
        cur = composite(cur, Image.open(find_cand(a.work, cand)), comp, crop)
    cs = None
    if a.ellipse:
        cs = with_ellipses(iris, [[float(v) for v in e.split(",")] for e in a.ellipse.split(";")])
    raw_de = measure_iris_delta_e(cur, normal, iris, cs)["dE"]
    out = apply_iris_lab_transfer(cur, normal, iris, cs)
    st = measure_iris_delta_e(out, normal, iris, cs)
    for _ in range(2):  # 高光／瞳孔不會被改動，平均值可能還差一點：最多再匹配 2 次，直到 ΔE < 2
        if st["dE"] < 2.0:
            break
        out = apply_iris_lab_transfer(out, normal, iris, cs)
        st = measure_iris_delta_e(out, normal, iris, cs)
    outdir = ensure_dir(os.path.join(a.work, "combined"))
    p = os.path.join(outdir, f"{a.name}.png")
    out.save(p)
    print(f"{a.name}: iris dE raw={raw_de:.2f} -> tx={st['dE']:.2f}  cand_lab={st.get('cand_lab')} norm_lab={st.get('norm_lab')}  -> {p}")


def cmd_pick(a, spec):
    final = ensure_dir(os.path.join(a.work, "final"))
    sources_path = os.path.join(a.work, "sources.json")
    sources = json.load(open(sources_path)) if os.path.exists(sources_path) else {}
    for spec_s in a.picks:
        expr, rest = spec_s.split("=", 1)
        name, _, out_expr = rest.partition("=>")  # 例：sad=<候選名>=>sad_candidate（另存為候選、不進 sources.json）
        out_expr = out_expr or expr
        src = (os.path.join(a.work, "combined", name[len("combined:"):] + ".png") if name.startswith("combined:")
               else os.path.join(a.work, f"selected_{a.round}", name + "__tx.png"))
        dst = os.path.join(final, f"{spec['char']}_{out_expr}.png")
        Image.open(src).save(dst)
        if not out_expr.endswith("_candidate"):
            sources[f"{spec['char']}/{out_expr}"] = dst
        print(f"{out_expr} <- {name}")
    json.dump(sources, open(sources_path, "w"), indent=1)
    print("sources ->", sources_path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["sheets", "pick", "combine"])
    ap.add_argument("--name")
    ap.add_argument("--base", default="normal")
    ap.add_argument("--ellipse")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out-dir", help="解開的 art_out 目錄（含 meta.json）")
    ap.add_argument("--round", default="r1")
    ap.add_argument("picks", nargs="*")
    a = ap.parse_intermixed_args()
    spec = load_spec(a.spec)
    {"sheets": cmd_sheets, "pick": cmd_pick, "combine": cmd_combine}[a.cmd](a, spec)

#!/usr/bin/env python3
"""幾何變形（liquify）做表情：保留 normal 的眼線／虹膜／高光像素，只把它們「搬動」。

為什麼：SDXL 重畫眼睛會把杏眼畫成圓眼、細線條（身分跑掉）。眼睛／眉毛／嘴改用位移場從 normal 變形，
像素本身仍來自 normal，所以一看就是同一個人；SDXL 只留給低 strength 的銜接修補（見 colab_inpaint 的 refine 任務）。

規格檔 spec["warps"][<表情>]：
  {
    "eyes": [ { "x_outer": 196, "x_inner": 252, "taper": 12, "slope": 0.15,
                "keys": [[v, 外側位移, 內側位移], ...] } ],     // v＝y - slope*(x - x_outer)（眼線的斜度，剪切座標）；位移單位 px，負＝往上，正＝往下。
                                                                //   外側→內側沿 x 線性內插；視窗左右各 taper px 平滑淡出
    "bumps": [ { "cx": 255, "cy": 380, "rx": 40, "ry": 14, "dx": 0, "dy": 3 } ],   // 高斯位移塊（嘴角等）
    "protect_mask": "warp_protect", "protect_blur": 6,                              // 該遮罩的 protect 區域（髮束／帽緣）不位移；blur 越大越不會在邊界撕裂
    "variants": { "a": {"amp": 0.7}, "b": {"amp": 1.0, "eyes": [...]} }            // amp 為整體位移倍率；variant 可覆寫 eyes／bumps
  }

用法：
  arch -arm64 /usr/bin/python3 scripts/colab/art/warp_expr.py --spec specs/kuro.json --expr shock --out-dir W/warps [--protect-mask NAME]
輸出：<out-dir>/<expr>_<variant>.png（RGBA，Alpha 沿用 normal → 外框 0px、Alpha 0 差異）
並寫 <out-dir>/spec_warp.json（bases 多了每個變形結果，給 prepare_inputs／postprocess 用）。
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import build_mask_600, ensure_dir, load_spec  # noqa: E402


def _smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def build_displacement(shape, w, amp, protect_w):
    """回傳 (dx_src, dy_src)：輸出像素 (x,y) 取樣來源 (x+dx_src, y+dy_src)。"""
    H, W = shape
    ys = np.arange(H, dtype=np.float64)
    map_dy = np.zeros((H, W), np.float32)
    map_dx = np.zeros((H, W), np.float32)
    for eye in w.get("eyes", []):
        xo, xi, tp = float(eye["x_outer"]), float(eye["x_inner"]), float(eye.get("taper", 10))
        x0, x1 = min(xo, xi) - tp, max(xo, xi) + tp
        slope = float(eye.get("slope", 0.0))
        ky = np.array([k[0] for k in eye["keys"]], float)
        for x in range(int(x0) - 1, int(x1) + 2):
            if x < 0 or x >= W:
                continue
            u = float(np.clip((x - xo) / (xi - xo), 0, 1))
            wx = float(_smooth((x - x0) / tp) * _smooth((x1 - x) / tp))
            shifts = np.array([k[1] + (k[2] - k[1]) * u for k in eye["keys"]], float) * wx * amp
            vs = ys - slope * (x - xo)  # 眼睛有斜度：在「剪切座標」v 上排關鍵幀，這樣眼線與虹膜的列才會對齊
            out_v = np.maximum.accumulate(vs + np.interp(vs, ky, shifts))  # 前向位移，保持單調
            map_dy[:, x] += (np.interp(vs, out_v, vs) - vs).astype(np.float32)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    for b in w.get("bumps", []):
        g = np.exp(-(((xx - b["cx"]) / b["rx"]) ** 2 + ((yy - b["cy"]) / b["ry"]) ** 2)).astype(np.float32)
        map_dx += -b.get("dx", 0.0) * amp * g  # 後向取樣：前向 +d ＝ 後向 -d
        map_dy += -b.get("dy", 0.0) * amp * g
    if protect_w is not None:
        keep = (1.0 - protect_w).astype(np.float32)
        map_dx *= keep
        map_dy *= keep
    return map_dx, map_dy


def protect_weight(spec, mask_name, blur=3.0):
    """spec['masks'][mask_name].protect 區域（髮束／帽緣）→ 0..1 權重（1＝不准動），邊緣羽化。"""
    _, protect = build_mask_600(spec["masks"][mask_name])
    if protect is None:
        return None
    arr = np.array(Image.fromarray(np.array(protect, dtype=np.uint8) * 255).filter(ImageFilter.GaussianBlur(blur)), np.float32) / 255.0
    return arr


def warp_image(rgb, w, amp=1.0, protect_w=None, sharpen=0.0):
    dx, dy = build_displacement(rgb.shape[:2], w, amp, protect_w)
    H, W = rgb.shape[:2]
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    out = cv2.remap(rgb, xx + dx, yy + dy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    if sharpen > 0:
        moved = (np.abs(dx) + np.abs(dy)) > 0.05
        blur = cv2.GaussianBlur(out, (0, 0), 1.0)
        sh = np.clip(out.astype(np.float32) + sharpen * (out.astype(np.float32) - blur), 0, 255).astype(np.uint8)
        out = np.where(moved[..., None], sh, out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--expr", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--base", default="normal")
    ap.add_argument("--protect-mask", help="spec['masks'] 內用來取 protect 區域的遮罩名（預設取 warps[expr].protect_mask）")
    ap.add_argument("--only", nargs="*", help="只輸出這些 variant")
    a = ap.parse_args()
    spec = load_spec(a.spec)
    w = spec["warps"][a.expr]
    out_dir = ensure_dir(a.out_dir)
    base = Image.open(spec["bases"][a.base]).convert("RGBA")
    rgb = np.array(base.convert("RGB"))
    alpha = base.split()[3]
    pm = a.protect_mask or w.get("protect_mask")
    pw = protect_weight(spec, pm, w.get("protect_blur", 3.0)) if pm else None
    derived = dict(spec)
    derived["bases"] = dict(spec["bases"])
    for name, v in w.get("variants", {"a": {"amp": 1.0}}).items():
        if a.only and name not in a.only:
            continue
        wv = dict(w, **{k: v[k] for k in ("eyes", "bumps") if k in v})  # variant 可覆寫 eyes／bumps
        o = warp_image(rgb, wv, v.get("amp", 1.0), pw, v.get("sharpen", w.get("sharpen", 0.0)))
        r, g, b = Image.fromarray(o).split()
        path = os.path.join(out_dir, f"{a.expr}_{name}.png")
        Image.merge("RGBA", (r, g, b, alpha)).save(path)
        derived["bases"][f"{a.expr}_{name}"] = path
        print("saved", path)
    sp = os.path.join(out_dir, "spec_warp.json")
    if os.path.exists(sp):  # 多個表情累加
        prev = json.load(open(sp))
        prev["bases"].update(derived["bases"])
        derived["bases"] = prev["bases"]
    json.dump(derived, open(sp, "w"), ensure_ascii=False, indent=1)
    print("spec ->", sp)


if __name__ == "__main__":
    main()

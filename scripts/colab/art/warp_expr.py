#!/usr/bin/env python3
"""幾何變形（liquify）做表情：保留 normal 的眼線／虹膜／高光像素，只把它們「搬動」。

為什麼：SDXL 重畫眼睛會把杏眼畫成圓眼、細線條（身分跑掉）。眼睛／眉毛／嘴改用位移場從 normal 變形，
像素本身仍來自 normal，所以一看就是同一個人；SDXL 只留給低 strength 的銜接修補（見 colab_inpaint 的 refine 任務）。

規格檔 spec["warps"][<表情>]：
  {
    "eyes": [ { "x_outer": 196, "x_inner": 252, "taper": 12, "slope": 0.15,
                "keys": [[v, 外側位移, 內側位移], ...] } ],     // v＝y - slope*(x - x_outer)（眼線的斜度，剪切座標）；位移單位 px，負＝往上，正＝往下。
                                                                //   外側→內側沿 x 線性內插；視窗左右各 taper px 平滑淡出
    // 眼的選配 "clean": {"v_top": 275, "v_bot": 284, "x_range": [198, 236], "ink_lo": 50, "ink_hi": 100}：
    //   拉伸區（關鍵幀 v_top～v_bot）的 cel 清理，把褐色暈染換成乾淨膚色漸層、墨線邊緣變銳利（細節見 clean_zones）。
    //   位移太大時，眉與眼瞼之間被拉伸的皮膚會糊掉；下眼瞼等有粗線的部位請用「兩個相同位移的關鍵幀」讓整條線剛性平移，不要跨在拉伸段。
    "bumps": [ { "cx": 255, "cy": 380, "rx": 40, "ry": 14, "dx": 0, "dy": 3 } ],   // 高斯位移塊（嘴角等）
    "protect_mask": "warp_protect", "protect_blur": 6,                              // 該遮罩的 protect 區域（髮束／帽緣）不位移；blur 越大越不會在邊界撕裂
    "variants": { "a": {"amp": 0.7}, "b": {"amp": 1.0, "eyes": [...]} }            // amp 為整體位移倍率；variant 可覆寫 eyes／bumps
  }

用法：
  arch -arm64 /usr/bin/python3 scripts/colab/art/warp_expr.py --spec specs/kuro.json --expr shock --out-dir W/warps [--protect-mask NAME]
輸出：<out-dir>/<expr>_<variant>.png（RGBA，Alpha 沿用 normal → 外框 0px、Alpha 0 差異）
並輸出 <expr>_<variant>_zone.png／_zone_normal.png（拉伸區遮罩，給 compare_2x.py --zone 量模糊度）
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


def _lum(rgb):
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def build_displacement(rgb, w, amp, protect_w):
    """回傳 (dx_src, dy_src, zones)：輸出像素 (x,y) 取樣來源 (x+dx_src, y+dy_src)；
    zones＝每欄「被拉伸的眉眼之間」在輸出圖上的範圍（給 clean_zones 用，eye 規格有 "clean" 才會記錄）。"""
    H, W = rgb.shape[:2]
    ys = np.arange(H, dtype=np.float64)
    map_dy = np.zeros((H, W), np.float32)
    map_dx = np.zeros((H, W), np.float32)
    zones = []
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
            if "clean" in eye:
                c = eye["clean"]
                va, vb = float(c["v_top"]), float(c["v_bot"])
                xr = c.get("x_range")  # 只清理這段 x（避開髮絲邊緣與眼白／虹膜的過渡像素，否則會出現階梯狀或褐色點線）
                if xr and not (xr[0] <= x <= xr[1]):
                    continue
                zones.append((x, va + float(np.interp(va, ky, shifts)), vb + float(np.interp(vb, ky, shifts)), slope * (x - xo), c))
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    for b in w.get("bumps", []):
        g = np.exp(-(((xx - b["cx"]) / b["rx"]) ** 2 + ((yy - b["cy"]) / b["ry"]) ** 2)).astype(np.float32)
        map_dx += -b.get("dx", 0.0) * amp * g  # 後向取樣：前向 +d ＝ 後向 -d
        map_dy += -b.get("dy", 0.0) * amp * g
    if protect_w is not None:
        keep = (1.0 - protect_w).astype(np.float32)
        map_dx *= keep
        map_dy *= keep
    return map_dx, map_dy, zones


def clean_zones(out, zones, protect_w):
    """眉毛上抬後，眉與眼瞼之間的皮膚被「拉伸」，會糊成褐色暈染、眉毛下緣與眼瞼上緣也變模糊（還會多出一條糊掉的雙層線）。
    只對拉伸區（關鍵幀 v_top～v_bot 之間）做 cel 風格清理：
      褐色／膚色像素（R-B >= min_rb、非藍灰髮色）依亮度 ink_lo→ink_hi 混合成乾淨的「膚色→眼瞼陰影」垂直漸層
      （亮度 < ink_lo 的真墨線不動；介於中間的模糊過渡像素被推向膚色，所以墨線邊緣變銳利、暈染消失）；
      非褐色的像素（黑色髮絲／眼線、藍灰髮）一律不動。"""
    if not zones:
        return out
    res = out.astype(np.float32)
    H, W = out.shape[:2]
    lum = 0.299 * res[..., 0] + 0.587 * res[..., 1] + 0.114 * res[..., 2]
    for x, top_v, bot_v, off, c in zones:
        skin = np.array(c.get("top_rgb", [236, 200, 178]), np.float32)
        shade = np.array(c.get("bottom_rgb", [176, 136, 120]), np.float32)
        lo, hi = c.get("ink_lo", 55), c.get("ink_hi", 88)
        pad = c.get("pad", 1)
        for y in range(max(int(np.floor(top_v + off)) - pad, 0), min(int(np.ceil(bot_v + off)) + pad, H - 1) + 1):
            px = res[y, x]
            if px[2] > px[0] + 4:  # 藍灰髮色：不動
                continue
            if px[0] - px[2] < c.get("min_rb", 20) and not lum[y, x] > c.get("white_lum", 190):  # 黑色墨線：不動；偏白的反光碎片視同膚色
                continue
            k = 1.0 - (float(protect_w[y, x]) if protect_w is not None else 0.0)
            t = float(np.clip((y - off - top_v) / max(bot_v - top_v, 1e-6), 0, 1))
            wsk = float(np.clip((lum[y, x] - lo) / (hi - lo), 0, 1))
            wsk = wsk * wsk * (3 - 2 * wsk)
            new = px * (1 - wsk) + (skin + (shade - skin) * t) * wsk
            res[y, x] = px * (1 - k) + new * k
    return np.clip(np.round(res), 0, 255).astype(np.uint8)


def zone_mask(shape, zones, pad=1):
    """拉伸區遮罩（600×1000 bool）：每欄 top_out～bot_out（含 pad），用來量「眉眼之間」的模糊度。"""
    H, W = shape
    m = np.zeros((H, W), bool)
    for x, top_v, bot_v, off, _c in zones:
        m[max(int(np.floor(top_v + off)) - pad, 0):min(int(np.ceil(bot_v + off)) + pad, H - 1) + 1, x] = True
    return m


def lap_var(rgb, mask):
    """遮罩內亮度 Laplacian 的變異數（越大＝邊緣越銳利；暈染／模糊會讓它變小）。"""
    g = _lum(rgb.astype(np.float32))
    lap = cv2.Laplacian(g, cv2.CV_32F, ksize=1)
    return float(lap[mask].var()) if mask.any() else 0.0


def protect_weight(spec, mask_name, blur=3.0):
    """spec['masks'][mask_name].protect 區域（髮束／帽緣）→ 0..1 權重（1＝不准動），邊緣羽化。"""
    _, protect = build_mask_600(spec["masks"][mask_name])
    if protect is None:
        return None
    arr = np.array(Image.fromarray(np.array(protect, dtype=np.uint8) * 255).filter(ImageFilter.GaussianBlur(blur)), np.float32) / 255.0
    return arr


def warp_image(rgb, w, amp=1.0, protect_w=None, sharpen=0.0):
    dx, dy, zones = build_displacement(rgb, w, amp, protect_w)
    H, W = rgb.shape[:2]
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    out = cv2.remap(rgb, xx + dx, yy + dy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    out = clean_zones(out, zones, protect_w)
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
        zones = build_displacement(rgb, wv, v.get("amp", 1.0), pw)[2]
        if zones:  # 拉伸區遮罩（新圖）與同一批欄位在 normal 上的對應區（amp=0），給 compare_2x 量模糊度
            Image.fromarray(zone_mask(rgb.shape[:2], zones).astype(np.uint8) * 255).save(os.path.join(out_dir, f"{a.expr}_{name}_zone.png"))
            Image.fromarray(zone_mask(rgb.shape[:2], build_displacement(rgb, wv, 0.0, pw)[2]).astype(np.uint8) * 255).save(
                os.path.join(out_dir, f"{a.expr}_{name}_zone_normal.png"))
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

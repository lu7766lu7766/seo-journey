"""立繪表情修圖共用函式庫（本機 CPU 用）。

- 規格檔（specs/<角色>.json）讀取
- 遮罩幾何（ellipse / polygon / rect）
- CIE LAB 轉換
- 虹膜偵測（chroma = 有色瞳；gray = 灰／黑瞳）、ΔE 量測、LAB 色彩匹配、虹膜移植
- 臉部放大圖貼片

macOS Apple Silicon 若 shell 在 Rosetta（`arch` 顯示 i386），請用 `arch -arm64 /usr/bin/python3` 執行。
"""
import json
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


# ---------------------------------------------------------------- 規格檔
def load_spec(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 遮罩幾何
def draw_shapes(shapes, size=(600, 1000), value=255):
    """shapes: [["ellipse", x0, y0, x1, y1], ["rect", x0, y0, x1, y1], ["polygon", [[x, y], ...]]]"""
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    for s in shapes:
        kind = s[0]
        if kind == "ellipse":
            d.ellipse(tuple(s[1:5]), fill=value)
        elif kind == "rect":
            d.rectangle(tuple(s[1:5]), fill=value)
        elif kind == "polygon":
            d.polygon([tuple(p) for p in s[1]], fill=value)
        else:
            raise ValueError(f"unknown shape {kind}")
    return m


def build_mask_600(mask_spec):
    """回傳 (raw_mask_600: L, protect_600: bool array)。protect 區域在合成與重繪時都歸零。"""
    raw = draw_shapes(mask_spec["add"])
    protect = np.array(draw_shapes(mask_spec.get("protect", []))) > 127
    return raw, protect


def finalize_mask(raw_600, protect_600, crop, blur_600=2.5, blur_1024=8.0):
    """回傳 (comp_600, inpaint_1024)。
    comp_600：合成回 600×1000 時用（羽化 blur_600，保護區歸零）。
    inpaint_1024：送進 SDXL 的遮罩（裁切放大到 1024，羽化 blur_1024，保護區歸零）。"""
    comp = raw_600.filter(ImageFilter.GaussianBlur(blur_600))
    c_arr = np.array(comp, dtype=np.uint8)
    c_arr[protect_600] = 0
    comp = Image.fromarray(c_arr)

    src = np.array(raw_600, dtype=np.uint8)
    src[protect_600] = 0
    cm = Image.fromarray(src).crop(tuple(crop)).resize((1024, 1024), Image.LANCZOS)
    if blur_1024 > 0:
        cm = cm.filter(ImageFilter.GaussianBlur(blur_1024))
    arr = np.clip((np.array(cm, dtype=np.float32) - 18.0) / 180.0 * 255.0, 0, 255).astype(np.uint8)
    hz = Image.fromarray((protect_600 * 255).astype(np.uint8)).crop(tuple(crop)).resize((1024, 1024), Image.NEAREST)
    arr[np.array(hz) > 127] = 0
    return comp, Image.fromarray(arr)


# ---------------------------------------------------------------- 色彩
def srgb_to_lab(rgb):
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    M = np.array([[0.4124564, 0.3575761, 0.1804375],
                  [0.2126729, 0.7151522, 0.0721750],
                  [0.0193339, 0.1191920, 0.9503041]])
    xyz = (lin @ M.T) / np.array([0.95047, 1.0, 1.08883])
    eps, kappa = 216.0 / 24389.0, 24389.0 / 27.0
    f = np.where(xyz > eps, np.cbrt(xyz), (kappa * xyz + 16.0) / 116.0)
    return np.stack([116.0 * f[..., 1] - 16.0, 500.0 * (f[..., 0] - f[..., 1]), 200.0 * (f[..., 1] - f[..., 2])], axis=-1)


def lab_to_srgb(lab):
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    fy = (L + 16.0) / 116.0
    fx, fz = a / 500.0 + fy, fy - b / 200.0
    eps, kappa = 216.0 / 24389.0, 24389.0 / 27.0
    xr = np.where(fx ** 3 > eps, fx ** 3, (116.0 * fx - 16.0) / kappa)
    yr = np.where(L > kappa * eps, ((L + 16.0) / 116.0) ** 3, L / kappa)
    zr = np.where(fz ** 3 > eps, fz ** 3, (116.0 * fz - 16.0) / kappa)
    xyz = np.stack([xr * 0.95047, yr, zr * 1.08883], axis=-1)
    Mi = np.array([[3.2404542, -1.5371385, -0.4985314],
                   [-0.9692660, 1.8760108, 0.0415560],
                   [0.0556434, -0.2040259, 1.0572252]])
    lin = np.clip(xyz @ Mi.T, 0.0, 1.0)
    return np.clip(np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(np.maximum(lin, 1e-8), 1 / 2.4) - 0.055), 0, 1)


# ---------------------------------------------------------------- 連通元件
def _components(binary):
    h, w = binary.shape
    seen = np.zeros_like(binary, dtype=bool)
    comps = []
    for sy in range(h):
        for sx in range(w):
            if binary[sy, sx] and not seen[sy, sx]:
                stack = [(sy, sx)]
                seen[sy, sx] = True
                pts = []
                while stack:
                    y, x = stack.pop()
                    pts.append((y, x))
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
                        ny, nx = y + dy, x + dx
                        if 0 <= ny < h and 0 <= nx < w and binary[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
                comps.append(pts)
    return comps


# ---------------------------------------------------------------- 虹膜偵測
class IrisSpec:
    """iris 規格（specs/<角色>.json 的 "iris"）。
    mode: "chroma"（藍／紫等有色瞳，b > r + chroma_gap）或 "gray"（灰瞳：亮度區間＋低彩度＋非膚色）。
    windows: 每隻眼的偵測視窗 [x0, y0, x1, y1]（600×1000 座標）。"""

    def __init__(self, d):
        self.mode = d.get("mode", "gray")
        self.windows = [tuple(w) for w in d["windows"]]
        self.lum = tuple(d.get("lum", (58, 125)))
        self.max_chroma = d.get("max_chroma", 45)
        self.min_pixels = d.get("min_pixels", 12)
        self.chroma_gap = d.get("chroma_gap", 12)
        self.grow_hi = d.get("grow_hi", 185)
        self.grow_px = d.get("grow_px", 3)
        self.ellipses = d.get("ellipses")  # 選配：每隻眼手動橢圓 [[cx,cy,rx,ry], ...]，與 windows 同順序


def _gray_mask(sub, lo, hi, max_chroma):
    r, g, b = sub[..., 0], sub[..., 1], sub[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return (lum >= lo) & (lum <= hi) & ((sub.max(2) - sub.min(2)) < max_chroma) & ((r - b) < 12)


def _open(m):
    img = Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    return np.array(img) > 127


def _largest(m):
    comps = _components(m)
    out = np.zeros_like(m)
    if comps:
        for y, x in max(comps, key=len):
            out[y, x] = True
    return out


def detect_iris(arr_rgba, window, spec, ellipse=None):
    """回傳視窗內的虹膜布林遮罩。
    gray 模式：先用窄亮度區間找虹膜核心（最大連通區塊），再往外長進相鄰的較亮灰色像素（淡灰虹膜），
    但不長進鞏膜（亮度 > grow_hi）。ellipse=[cx, cy, rx, ry]（600×1000 座標）可手動指定虹膜範圍，
    此時直接取橢圓內「非睫毛（太暗）、非鞏膜（太亮）」的像素。"""
    x0, y0, x1, y1 = window
    sub = arr_rgba[y0:y1, x0:x1, :3].astype(np.float32)
    r, g, b = sub[..., 0], sub[..., 1], sub[..., 2]
    if ellipse is not None:
        cx, cy, rx, ry = ellipse
        yy, xx = np.mgrid[y0:y1, x0:x1]
        inside = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1.0
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        return inside & (lum >= 40) & (lum <= 200) & ((sub.max(2) - sub.min(2)) < 50)
    if spec.mode == "chroma":
        m = (b > r + spec.chroma_gap) & (b > 70) & ~((r > 215) & (g > 215) & (b > 215))
        m2 = _open(m)
        return _largest(m2) if m2.any() else m2
    core = _largest(_open(_gray_mask(sub, spec.lum[0], spec.lum[1], spec.max_chroma)))
    if core.sum() < spec.min_pixels:  # 虹膜比預期淡：改用寬區間再找一次
        core = _largest(_open(_gray_mask(sub, spec.lum[0], spec.grow_hi, spec.max_chroma)))
    if not core.any():
        return core
    near = np.array(Image.fromarray((core * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(2 * spec.grow_px + 1))) > 127
    grown = core | (near & _gray_mask(sub, spec.lum[0], spec.grow_hi, spec.max_chroma))
    return _largest(_open(grown) | core)


def with_ellipses(spec, ellipses):
    """回傳一份指定手動虹膜橢圓的 IrisSpec 複本（給候選圖用；normal 仍用自動偵測）。"""
    import copy
    c = copy.copy(spec)
    c.ellipses = ellipses
    return c


def iris_stats(arr_rgba, spec):
    pts = []
    for i, w in enumerate(spec.windows):
        m = detect_iris(arr_rgba, w, spec, spec.ellipses[i] if spec.ellipses else None)
        if m.sum() >= spec.min_pixels:
            x0, y0, x1, y1 = w
            pts.append(arr_rgba[y0:y1, x0:x1, :3][m].astype(np.float32) / 255.0)
    if not pts:
        return None
    lab = srgb_to_lab(np.concatenate(pts, axis=0))
    return lab.mean(axis=0), lab.std(axis=0), len(lab)


def measure_iris_delta_e(cand, norm, spec, cand_spec=None):
    """cand、norm 皆為 RGBA（PIL Image 或 ndarray）。回傳 dict（dE＝雙眼虹膜 LAB 平均距離）。"""
    ca = np.array(cand.convert("RGBA")) if isinstance(cand, Image.Image) else cand
    na = np.array(norm.convert("RGBA")) if isinstance(norm, Image.Image) else norm
    n, c = iris_stats(na, spec), iris_stats(ca, cand_spec or spec)
    if n is None or c is None:
        return {"dE": 99.9, "cand_px": 0 if c is None else c[2], "norm_px": 0 if n is None else n[2]}
    return {
        "dE": float(np.linalg.norm(c[0] - n[0])),
        "cand_px": int(c[2]), "norm_px": int(n[2]),
        "cand_lab": [round(float(v), 2) for v in c[0]],
        "norm_lab": [round(float(v), 2) for v in n[0]],
    }


def apply_iris_lab_transfer(cand_img, norm_img, spec, cand_spec=None):
    """在候選圖虹膜遮罩內做 LAB 平均／標準差匹配到 normal，保留極亮高光與極暗瞳孔。"""
    cand = np.array(cand_img.convert("RGBA"))
    norm = np.array(norm_img.convert("RGBA"))
    cs = cand_spec or spec
    n, c = iris_stats(norm, spec), iris_stats(cand, cs)
    if n is None or c is None:
        return Image.fromarray(cand)
    n_mean, n_std, c_mean, c_std = n[0], np.maximum(n[1], 1e-3), c[0], np.maximum(c[1], 1e-3)
    scale = np.clip(n_std / c_std, 0.70, 1.45)
    out = cand.copy()
    for i, w in enumerate(spec.windows):
        x0, y0, x1, y1 = w
        m = detect_iris(cand, w, cs, cs.ellipses[i] if cs.ellipses else None)
        if m.sum() < spec.min_pixels:
            continue
        sub = cand[y0:y1, x0:x1, :3].astype(np.float32)
        mapped = np.clip(lab_to_srgb((srgb_to_lab(sub / 255.0) - c_mean) * scale + n_mean) * 255.0, 0, 255)
        mf = np.array(Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)), dtype=np.float32) / 255.0
        hi_w = np.clip((240.0 - sub.min(axis=2)) / 20.0, 0.0, 1.0)
        dk_w = np.clip((sub.max(axis=2) - 35.0) / 20.0, 0.0, 1.0)
        wgt = (mf * hi_w * dk_w)[..., None]
        out[y0:y1, x0:x1, :3] = np.clip(np.round(sub * (1 - wgt) + mapped * wgt), 0, 255).astype(np.uint8)
    return Image.fromarray(out)


# ---------------------------------------------------------------- 臉部放大圖貼片
def flat_on(im_rgba, bg=(170, 175, 185)):
    return Image.alpha_composite(Image.new("RGBA", im_rgba.size, bg + (255,)), im_rgba.convert("RGBA")).convert("RGB")


def zoom_tile(path_or_img, zoom_box, label, color=(235, 242, 255), tile_w=280, factor=None):
    im = Image.open(path_or_img).convert("RGBA") if isinstance(path_or_img, str) else path_or_img.convert("RGBA")
    crop = flat_on(im).crop(tuple(zoom_box))
    if factor:
        crop = crop.resize((crop.width * factor, crop.height * factor), Image.LANCZOS)
    else:
        crop = crop.resize((tile_w, int(tile_w * crop.height / crop.width)), Image.LANCZOS)
    tile = Image.new("RGB", (crop.width, crop.height + 34), (24, 28, 36))
    tile.paste(crop, (0, 34))
    ImageDraw.Draw(tile).text((8, 10), label, fill=color)
    return tile


def sprite_stats(im_rgba, ref_rgba):
    """外框偏移（px）與 Alpha 差異像素數（對照 ref）。"""
    a, r = np.array(im_rgba.convert("RGBA")), np.array(ref_rgba.convert("RGBA"))

    def bbox(x):
        ys, xs = np.where(x[:, :, 3] > 20)
        return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())

    shift = max(abs(p - q) for p, q in zip(bbox(a), bbox(r)))
    adiff = int((np.abs(a[:, :, 3].astype(int) - r[:, :, 3].astype(int)) > 1).sum())
    return shift, adiff


def ensure_dir(p):
    os.makedirs(p, exist_ok=True)
    return p


# ---------------------------------------------------------------- 身分指標（眼部與 normal 有多像）
def _lum(rgb):
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def ssim_gray(a, b, win=11, sigma=1.5):
    """標準 SSIM（高斯窗），a、b 為同尺寸亮度陣列（0–255）。"""
    import cv2
    a, b = a.astype(np.float64), b.astype(np.float64)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    g = lambda x: cv2.GaussianBlur(x, (win, win), sigma)  # noqa: E731
    mu_a, mu_b = g(a), g(b)
    saa, sbb, sab = g(a * a) - mu_a ** 2, g(b * b) - mu_b ** 2, g(a * b) - mu_a * mu_b
    s = ((2 * mu_a * mu_b + c1) * (2 * sab + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (saa + sbb + c2))
    return float(s.mean())


def _iris_center(arr_rgba, window, spec):
    m = detect_iris(arr_rgba, window, spec)
    if m.sum() < spec.min_pixels:
        return None
    ys, xs = np.nonzero(m)
    return window[0] + float(xs.mean()), window[1] + float(ys.mean())


def eye_identity(cand_rgba, norm_rgba, spec, half=(30, 15), dark=60, tol=2):
    """眼部（眼線＋虹膜）與 normal 的身分指標。每隻眼以「虹膜中心」為錨點各裁一塊（±half），所以表情造成的整體位移不會扣分，
    只比眼型／線條／虹膜本身有多像。
      ssim       兩塊眼睛亮度的 SSIM
      edge_f1    深色線條（眼線／睫毛／瞳孔，亮度 < dark）與 normal 的重合度 F1，容許 tol px
      line_ratio 深色像素數 / normal 的（線條粗細比；1.0＝跟 normal 一樣粗，< 0.7＝被畫得太細）
    """
    import cv2
    ca = np.array(cand_rgba.convert("RGBA")) if isinstance(cand_rgba, Image.Image) else cand_rgba
    na = np.array(norm_rgba.convert("RGBA")) if isinstance(norm_rgba, Image.Image) else norm_rgba
    ss, tp_c, tp_n, n_c, n_n = [], 0.0, 0.0, 0, 0
    hx, hy = half
    for w in spec.windows:
        cn, cc = _iris_center(na, w, spec), _iris_center(ca, w, spec)
        if cn is None or cc is None:
            continue
        crops = []
        for arr, (cx, cy) in ((ca, cc), (na, cn)):
            x0, y0 = int(round(cx)) - hx, int(round(cy)) - hy
            crops.append(_lum(arr[y0:y0 + 2 * hy, x0:x0 + 2 * hx, :3].astype(np.float32)))
        lc, ln = crops
        ss.append(ssim_gray(lc, ln))
        dc, dn = lc < dark, ln < dark
        near_n = cv2.distanceTransform((~dn).astype(np.uint8), cv2.DIST_L2, 3) <= tol
        near_c = cv2.distanceTransform((~dc).astype(np.uint8), cv2.DIST_L2, 3) <= tol
        tp_c += float((dc & near_n).sum()); n_c += int(dc.sum())
        tp_n += float((dn & near_c).sum()); n_n += int(dn.sum())
    prec, rec = tp_c / max(n_c, 1), tp_n / max(n_n, 1)
    return {"ssim": round(float(np.mean(ss)) if ss else 0.0, 4), "edge_f1": round(2 * prec * rec / max(prec + rec, 1e-9), 4),
            "line_ratio": round(n_c / max(n_n, 1), 3)}

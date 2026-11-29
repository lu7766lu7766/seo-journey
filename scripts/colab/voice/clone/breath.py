"""句首／句尾吸氣偵測與裁切（純 numpy，本機與 VM 都能跑）。

背景：複製模式會把錨點本身的換氣「遺傳」到候選句（Gemini 實聽 316 段：成年女性、凜、NPC 少女約 1/3～1/2 的候選句首有大吸氣）。
做法：不依賴 ASR（時間戳太粗），直接看波形——
  * 40 ms 視窗、10 ms 步長，算每幀的能量（dB）、自相關有聲度（65–450 Hz）。
  * 語音位準 L ＝ 能量的 90 百分位；「有聲起點」＝第一段連續 ≥ 4 幀、有聲度 > 0.5 且能量 > L − 22 dB 的位置；「有聲終點」同理從尾端找。
  * 句首區域＝有聲起點之前。區域內「無聲、能量在 L−42 ～ L−8 dB」的幀稱為雜訊幀；最長的連續雜訊幀段＝吸氣候選。
    吸氣＝長度 ≥ 150 ms 且平均位準 ≤ L − 26 dB（吸氣比語音小聲很多；清擦音起音〔s、sh、x〕又短又接近語音位準，不會誤判）。
  * 裁切：吸氣段結束到有聲起點之間，要有一段 ≥ 30 ms、比吸氣更安靜（≤ 吸氣平均 − 4 dB）的「谷」才算裁得乾淨；在谷的中心下刀（淡入 8 ms）。
    沒有谷（吸氣緊貼著語音）＝裁不乾淨，不裁、標記 `untrimmable`（量產時當守門失敗，優先選其他候選）。
  * 句尾同理（有聲終點之後的雜訊段 ≥ 150 ms 且 ≤ L − 26 dB），在谷中心下刀、淡出 8 ms。
只處理「句首／句尾」；句中換氣沒辦法用裁切處理，只在 `mid_noise_ms`（句中最長無聲雜訊段）記錄，不擋。
驗證見 tests_breath.py 與 docs/voice-casting.md §16（用 Gemini 聽審報告的標註對 216 個試產候選驗證）。
"""

import numpy as np

WIN, HOP = 0.04, 0.01
MIN_RUN_MS = 150
MAX_REL_DB = -26.0  # 吸氣平均位準上限（相對語音位準）
NOISE_BAND = (-42.0, -8.0)
VALLEY_MS = 30
VALLEY_DROP_DB = 4.0
FADE_S = 0.008


def _frames(w, sr):
    n, h = int(WIN * sr), int(HOP * sr)
    k = (len(w) - n) // h + 1
    if k < 8:
        return None
    idx = np.arange(n)[None, :] + h * np.arange(k)[:, None]
    return w[idx] * np.hanning(n)[None, :], h


def _features(w, sr):
    fr = _frames(np.asarray(w, dtype=np.float32), sr)
    if fr is None:
        return None
    x, h = fr
    db = 20 * np.log10(np.sqrt((x**2).mean(1)) + 1e-9)
    spec = np.abs(np.fft.rfft(x, axis=1)) ** 2
    ac = np.fft.irfft(spec, axis=1)
    ac = ac / (ac[:, :1] + 1e-12)
    lo, hi = int(sr / 450), int(sr / 65)
    voiced = ac[:, lo:hi].max(1)
    return db, voiced, h / sr


def _first_run(mask, k=4):
    for i in range(len(mask) - k + 1):
        if mask[i : i + k].all():
            return i
    return None


def _longest_run(flags):
    best, cur, end, bs, be = 0, 0, 0, 0, 0
    for i, f in enumerate(flags):
        cur = cur + 1 if f else 0
        if cur > best:
            best, bs, be = cur, i - cur + 1, i + 1
    return bs, be  # [bs, be)


def _edge(db, voiced, L, lo_i, hi_i, hs, side):
    """[lo_i, hi_i) 這個區域（句首或句尾）內最長的雜訊段。回傳 dict 或 None（區域太短／沒有雜訊）。"""
    if hi_i - lo_i < 3:
        return None
    rel = db[lo_i:hi_i] - L
    noisy = (rel > NOISE_BAND[0]) & (rel < NOISE_BAND[1]) & (voiced[lo_i:hi_i] < 0.5)
    bs, be = _longest_run(noisy)
    if be - bs == 0:
        return {"run_ms": 0.0, "mean_rel": None, "breath": False, "valley": None, "a": lo_i, "b": lo_i}
    a, b = lo_i + bs, lo_i + be
    mean_rel = float(rel[bs:be].mean())
    breath = (b - a) * hs * 1000 >= MIN_RUN_MS and mean_rel <= MAX_REL_DB
    # 谷：吸氣段與語音之間（句首：b ~ 語音起點；句尾：語音終點 ~ a），≥ 30 ms 且比吸氣平均更安靜
    need = int(VALLEY_MS / (hs * 1000))
    lvl = db[a:b].mean() - VALLEY_DROP_DB
    g0, g1 = (b, hi_i) if side == "lead" else (lo_i, a)
    valley = None
    best = None
    for i in range(g0, g1 - need + 1):
        if (db[i : i + need] <= lvl).all():
            valley = (i, i + need)
            if best is None:
                best = valley
            if side == "lead":
                break  # 句首取最靠近吸氣的谷
            best = valley
    return {"run_ms": round((b - a) * hs * 1000, 0), "mean_rel": round(mean_rel, 1), "breath": bool(breath), "valley": best, "a": a, "b": b}


def scan(w, sr):
    """偵測句首／句尾吸氣。回傳 dict：lead／tail（各含 run_ms、mean_rel、breath、cut_s〔下刀秒數，裁不乾淨為 None〕、trimmable）、mid_noise_ms、t_voiced_s。太短或找不到有聲段 → ok=False。"""
    f = _features(w, sr)
    if f is None:
        return {"ok": False}
    db, voiced, hs = f
    L = float(np.percentile(db, 90))
    v = (voiced > 0.5) & (db > L - 22)
    first = _first_run(v)
    last_rev = _first_run(v[::-1])
    if first is None or last_rev is None:
        return {"ok": False}
    last_end = len(v) - last_rev
    out = {"ok": True, "L": round(L, 1), "t_voiced_s": round(first * hs, 3), "t_voiced_end_s": round(last_end * hs, 3), "duration_s": round(len(w) / sr, 3)}
    for side, (lo, hi) in (("lead", (0, first)), ("tail", (last_end, len(db)))):
        e = _edge(db, voiced, L, lo, hi, hs, side)
        if e is None:
            out[side] = {"run_ms": 0.0, "mean_rel": None, "breath": False, "cut_s": None, "trimmable": None}
            continue
        cut = None
        if e["breath"] and e["valley"] is not None:
            need = int(VALLEY_MS / (hs * 1000))
            cut = round((e["valley"][0] + (need - 1) / 2) * hs + WIN / 2, 3)  # 谷中心（幀中心時間）
        out[side] = {"run_ms": e["run_ms"], "mean_rel": e["mean_rel"], "breath": e["breath"], "cut_s": cut, "trimmable": (cut is not None) if e["breath"] else None}
    # 句中最長無聲雜訊段（只記錄）：有聲起點與終點之間
    mid = db[first:last_end] - L
    mnoisy = (mid > NOISE_BAND[0]) & (mid < NOISE_BAND[1]) & (voiced[first:last_end] < 0.5)
    ms, me = _longest_run(mnoisy)
    out["mid_noise_ms"] = round((me - ms) * hs * 1000, 0)
    return out


def strip(w, sr, info=None):
    """裁掉可裁乾淨的句首／句尾吸氣。回傳 (新波形, info)；info["lead"/"tail"]["trimmed"] 表示有沒有裁、裁了幾秒；
    info["breath_left"] ＝ 偵測到吸氣但裁不乾淨（untrimmable）。"""
    w = np.asarray(w, dtype=np.float32)
    info = info or scan(w, sr)
    if not info.get("ok"):
        return w, dict(info, breath_left=False)
    s0, s1 = 0, len(w)
    left = False
    for side in ("lead", "tail"):
        e = info[side]
        e["trimmed"] = 0.0
        if not e["breath"]:
            continue
        if e["cut_s"] is None:
            left = True
            continue
        c = int(e["cut_s"] * sr)
        if side == "lead":
            s0 = max(s0, c)
            e["trimmed"] = round(c / sr, 3)
        else:
            s1 = min(s1, c)
            e["trimmed"] = round((len(w) - c) / sr, 3)
    out = w[s0:s1].copy()
    nf = int(FADE_S * sr)
    if s0 > 0 and len(out) > 2 * nf:
        out[:nf] *= np.linspace(0, 1, nf, dtype=np.float32)
    if s1 < len(w) and len(out) > 2 * nf:
        out[-nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
    return out, dict(info, breath_left=left)


TIGHT_LEAD_S, TIGHT_TAIL_S = 0.02, 0.06


def trim_ref(w, sr):
    """參考音檔用：先裁掉偵測到的句首／句尾吸氣（`strip`），再把頭尾收緊——句首只留有聲起點前 20 ms、句尾只留有聲終點後 60 ms（原始 take 尾端常有 0.1～0.5 秒的衰減／靜音；
    複製時模型接在參考音檔「後面」續寫，尾端越乾淨、句與句之間的停頓越短，越不容易在句首先吸一口氣）。逐字稿不受影響。
    回傳 (新波形, info)；info["tight"] ＝ 收緊前後各裁掉幾秒。偵測不到有聲段就原樣回傳。"""
    w = np.asarray(w, dtype=np.float32)
    out, info = strip(w, sr)
    sc = scan(out, sr)
    if not sc.get("ok"):
        return out, dict(info, tight=[0.0, 0.0])
    s0 = max(0, int((sc["t_voiced_s"] - TIGHT_LEAD_S) * sr))
    s1 = min(len(out), int((sc["t_voiced_end_s"] + TIGHT_TAIL_S) * sr))
    t = out[s0:s1].copy()
    nf = int(FADE_S * sr)
    if s0 > 0 and len(t) > 2 * nf:
        t[:nf] *= np.linspace(0, 1, nf, dtype=np.float32)
    if s1 < len(out) and len(t) > 2 * nf:
        t[-nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
    return t, dict(info, tight=[round(s0 / sr, 3), round((len(out) - s1) / sr, 3)])

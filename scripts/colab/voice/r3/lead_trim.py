"""第七輪：句首縮寫的「前綴墊字再裁切」與句首縮寫守門（只用 numpy／標準函式庫，本機與 VM 都能跑）。

問題：Qwen3-TTS 句首的 SEO（不論送「SEO」「S E O」「S、E、O」）會被念成「四歐／思歐／CO」，E 被吞掉；同樣的寫法放在句中卻念得對。
做法 (a)：送字前面墊一個前綴（「本次的，」），讓 SEO 變成句中，生成後把前綴那一段裁掉。

裁切（`trim_prefix`）：
  1. 10 ms 一幀（視窗 20 ms）算 RMS，單位 dB，以整段最大值為 0 dB。
  2. 第一個有聲幀之後找「靜音間隙」：連續 ≥ `GAP_MIN_S` 且 ≤ 門檻（−40 dB，不行再放寬到 −35／−30）。間隙必須落在「前綴有聲段至少 `PREFIX_MIN_S`」之後、
     且間隙之後還有至少 `REST_MIN_S` 的有聲段。取**最早**一個長度 ≥ `GAP_PICK_S` 的間隙（前綴就是句首第一段話，它後面的逗號停頓就是第一個像樣的間隙；
     後面「S、E、O」字母之間與「講評：」的停頓都在它之後）；沒有就退而取最長的。
  3. 切點 = 間隙的正中央 → 離前綴尾與離 SEO 起音都至少是間隙的一半，不會吃到 SEO 的起音、也不會留下前綴的尾音。
  4. 回報 cut_s、間隙起訖、離兩端的餘裕（ms）、使用的門檻。找不到合格間隙 → ok=False（這個 take 直接淘汰，不硬切）。
  真正的把關在 VM 端：裁切後的音檔重新 ASR，開頭必須是 SEO；被裁掉的前綴段也要 ASR，不能含拉丁字母（= 沒有切到 S 的起音）。

句首縮寫守門（`head_check`，實作在 r3_common）：轉寫（Paraformer）正規化後必須以「SEO」開頭（「S E O」「S-E-O」「seo」都算，空白標點大小寫不分），
開頭是「四欧／思欧／四字欧／斯欧／CO／ICU／SU」一律擋掉（ASR 把「S、E、O」聽成這些 = 實際就是被念錯了）。
"""

import numpy as np

PREFIX = "本次的，"  # 句首縮寫自動加的前綴（正式規則；r7 實測結果見 docs/voice-casting.md §14）
FRAME_S = 0.010
WIN_S = 0.020
GAP_MIN_S = 0.040
GAP_PICK_S = 0.120  # 取「最早的」長度 ≥ 這個值的間隙（前綴後的逗號停頓，實測第六輪音檔的逗號停頓 0.3～1.0 秒）；沒有就退而取最長的（≥ GAP_MIN_S）
PREFIX_MIN_S = 0.15  # 前綴的有聲段至少這麼長，才算「已經過了前綴」（「嗯，」可能只有 0.2 秒）
REST_MIN_S = 1.0  # 間隙之後至少還有這麼長的有聲段
SEARCH_S = 2.0  # 只在第一個有聲幀之後的這段時間內找間隙
THRESHOLDS_DB = (-40.0, -35.0, -30.0)  # 由嚴到鬆；越嚴的門檻代表間隙越乾淨


def frame_db(wav, sr):
    """每 10 ms 一幀的 RMS（dB，相對整段最大值）。回傳 (db 陣列, 每幀樣本數 hop)。"""
    w = np.asarray(wav, dtype=np.float64)
    hop = max(1, int(round(FRAME_S * sr)))
    win = max(hop, int(round(WIN_S * sr)))
    if len(w) < win:
        return np.array([-120.0]), hop
    c = np.concatenate([[0.0], np.cumsum(w * w)])
    starts = np.arange(0, len(w) - win + 1, hop)
    rms = np.sqrt((c[starts + win] - c[starts]) / win)
    peak = rms.max()
    if peak <= 1e-9:
        return np.full(len(starts), -120.0), hop
    return 20 * np.log10(np.maximum(rms, 1e-9) / peak), hop


def _runs(mask):
    """布林陣列 → [(起, 迄)) 連續 True 的區段（幀索引）。"""
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def trim_prefix(wav, sr):
    """裁掉前綴。回傳 (裁切後的 wav 或 None, info)。info：ok、reason、cut_s、gap_start_s／gap_end_s／gap_ms、margin_before_ms／margin_after_ms、thr_db、prefix_voiced_s、voiced_start_s。"""
    wav = np.asarray(wav, dtype=np.float32)
    db, hop = frame_db(wav, sr)
    fs = hop / sr
    info = {"ok": False, "reason": "no_gap", "cut_s": None, "thr_db": None}
    for thr in THRESHOLDS_DB:
        quiet = db <= thr
        voiced = ~quiet
        if not voiced.any():
            info["reason"] = "silent"
            return None, info
        v0 = int(np.argmax(voiced))  # 第一個有聲幀
        lo = v0 + int(round(PREFIX_MIN_S / fs))
        hi = v0 + int(round(SEARCH_S / fs))
        cands = []
        for a, b in _runs(quiet):
            # 連續安靜的幀 a..b-1：每一幀的 20 ms 視窗都低於門檻，所以它們的聯集 [a·fs, (b-1)·fs+WIN) 整段都是靜音
            gs, ge = a * fs, (b - 1) * fs + WIN_S
            if a < lo or a > hi or ge - gs < GAP_MIN_S - 1e-9:
                continue
            if voiced[b:].sum() * fs < REST_MIN_S:  # 間隙之後的有聲段不夠長 → 這是句尾的靜音，不是前綴後的停頓
                continue
            if voiced[v0:a].sum() * fs < PREFIX_MIN_S:
                continue
            cands.append((gs, ge))
        if not cands:
            continue
        early = [g for g in cands if g[1] - g[0] >= GAP_PICK_S - 1e-9]
        gs, ge = early[0] if early else max(cands, key=lambda g: g[1] - g[0])
        cut = (gs + ge) / 2.0
        info.update(
            ok=True,
            reason="ok",
            cut_s=round(cut, 3),
            gap_start_s=round(gs, 3),
            gap_end_s=round(ge, 3),
            gap_ms=round((ge - gs) * 1000, 1),
            margin_before_ms=round((cut - gs) * 1000, 1),
            margin_after_ms=round((ge - cut) * 1000, 1),
            thr_db=thr,
            voiced_start_s=round(v0 * fs, 3),
            prefix_voiced_s=round(float(voiced[v0 : int(round(gs / fs))].sum() * fs), 3),
        )
        return wav[int(round(cut * sr)) :].copy(), info
    return None, info


# ---- 句首縮寫守門：實作在 r3_common（produce.py 的 gate 也用），這裡轉出，produce_r7.py 與測試沿用 lead_trim.head_check
from r3_common import BLOCKED_HEAD, head_check, starts_with_acronym  # noqa: E402,F401

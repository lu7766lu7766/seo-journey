"""音色一致性量測（純 numpy，本機即可跑）：新管線（複製模式候選）對舊成品（public/audio/voice，設計模式）。

輸入是每個編碼器（campplus／ecapa／wavlm）的說話人嵌入矩陣、每列的聲音與句子 id，以及每個聲音的錨點（參考音檔）嵌入。量三件事：
  1. 對錨點的相似度分佈：每個聲音所有 take 與「使用者選定的那段錄音」的餘弦；越高、越集中＝音色越像、越穩。
  2. 兩兩相似度分佈：同聲音、不同句子的 take 兩兩餘弦；低尾（p10、最小值）代表「同一個角色出現一個聽起來不像的 take」。同一句的不同候選另算（只有新管線有，反映取樣本身的變異）。
  3. 說話人辨識正確率與間隔：每個 take 的最近錨點是不是自己的聲音（8 選 1）、自己錨點相似度減去最像的別人錨點的相似度。這同時也是在衡量「這個編碼器夠不夠強」——
     對舊成品，正確率低是『音色真的飄了』與『編碼器分不出相近的合成女聲』兩種可能的混合；對新管線，正確率高才說明編碼器能用。
另外有 F0 離散度（p90／p10）。所有函式都吃已正規化或可正規化的矩陣；缺嵌入的列（NaN）自動略過。
"""

import numpy as np


def normalize(m):
    m = np.asarray(m, dtype=np.float64)
    return m / (np.linalg.norm(m, axis=-1, keepdims=True) + 1e-12)


def valid_rows(m):
    m = np.asarray(m)
    return ~np.isnan(m).any(axis=1)


def summ(values):
    v = np.asarray([x for x in values if x is not None and not np.isnan(x)], dtype=np.float64)
    if len(v) == 0:
        return {"n": 0}
    q = np.percentile(v, [5, 10, 50, 90])
    return {"n": int(len(v)), "mean": round(float(v.mean()), 4), "std": round(float(v.std()), 4), "min": round(float(v.min()), 4), "p05": round(float(q[0]), 4), "p10": round(float(q[1]), 4), "median": round(float(q[2]), 4), "p90": round(float(q[3]), 4), "max": round(float(v.max()), 4)}


def anchor_sims(embs, anchor):
    return normalize(embs) @ normalize(anchor)


def pairwise(embs, line_ids, same_line=False):
    """同一組 take 兩兩餘弦（上三角）。same_line=False：只取「不同句子」的配對；True：只取「同一句、不同候選」的配對。"""
    e = normalize(embs)
    s = e @ e.T
    ids = np.asarray(line_ids)
    same = ids[:, None] == ids[None, :]
    iu = np.triu_indices(len(e), k=1)
    mask = same[iu] if same_line else ~same[iu]
    return s[iu][mask]


def id_accuracy(embs, voices, anchors):
    """embs: (n, d)、voices: 長度 n 的聲音名、anchors: {voice: 向量}。回傳 (正確率, 平均間隔 own − best_other, 逐 take 的是否正確)。"""
    names = sorted(anchors)
    A = normalize(np.stack([anchors[v] for v in names]))
    s = normalize(embs) @ A.T
    ok, margin = [], []
    for row, v in zip(s, voices):
        own = names.index(v)
        other = np.max(np.delete(row, own))
        ok.append(int(np.argmax(row) == own))
        margin.append(row[own] - other)
    return float(np.mean(ok)), float(np.mean(margin)), ok


def analyze_group(embs, voices, line_ids, anchors, f0=None):
    """一組 take（同一個管線、同一個編碼器）→ 每個聲音的統計＋整體。embs 的 NaN 列略過。"""
    embs = np.asarray(embs, dtype=np.float64)
    voices = np.asarray(voices)
    line_ids = np.asarray(line_ids)
    keep = valid_rows(embs)
    embs, voices, line_ids = embs[keep], voices[keep], line_ids[keep]
    f0 = None if f0 is None else np.asarray(f0, dtype=np.float64)[keep]
    out = {"per_voice": {}}
    acc, mar, oks = id_accuracy(embs, voices, anchors) if len(embs) else (None, None, [])
    out["id_accuracy"] = None if acc is None else round(acc, 4)
    out["id_margin"] = None if mar is None else round(mar, 4)
    for v in sorted(anchors):
        sel = voices == v
        if not sel.any():
            continue
        e = embs[sel]
        sims = anchor_sims(e, anchors[v])
        others = voices != v
        o = anchor_sims(embs[others], anchors[v]) if others.any() else np.array([])
        d = {"anchor_sim": summ(sims), "pair_diff_line": summ(pairwise(e, line_ids[sel])), "pair_same_line": summ(pairwise(e, line_ids[sel], same_line=True)),
             "other_voices_max": round(float(o.max()), 4) if len(o) else None, "id_accuracy": round(float(np.mean([oks[i] for i in np.where(sel)[0]])), 4) if oks else None}
        c = normalize(e.mean(axis=0))
        d["centroid_sim"] = summ(normalize(e) @ c)
        if f0 is not None:
            fv = f0[sel]
            fv = fv[fv > 0]
            if len(fv):
                p = np.percentile(fv, [10, 50, 90])
                d["f0"] = {"n": int(len(fv)), "p10": round(float(p[0]), 1), "median": round(float(p[1]), 1), "p90": round(float(p[2]), 1), "spread": round(float((p[2] - p[0]) / p[1]), 3), "min": round(float(fv.min()), 1), "max": round(float(fv.max()), 1)}
        out["per_voice"][v] = d
    return out


def floor_to(x, step):
    return float(np.floor(x / step) * step)


def ceil_to(x, step):
    return float(np.ceil(x / step) * step)


def suggest_f0(values, lo_pct=2, hi_pct=98, margin=0.12, step=5):
    """通過其他守門的候選的 F0 中位數 → 建議區間：[p2×(1−margin)、p98×(1+margin)]，取到 5 Hz 的倍數。樣本少（< 8）就回傳 None（不建議）。"""
    v = np.asarray([x for x in values if x and x > 0])
    if len(v) < 8:
        return None
    lo, hi = np.percentile(v, [lo_pct, hi_pct])
    return [int(floor_to(lo * (1 - margin), step)), int(ceil_to(hi * (1 + margin), step))]


def suggest_sim_min(sims, margin=0.05, step=0.02, floor=0.0):
    """新管線候選對錨點相似度 → 建議門檻：p5 − margin，向下取到 0.02 的倍數（同 docs 的校準做法）。樣本少（< 8）回傳 None。"""
    v = np.asarray([x for x in sims if x is not None and not np.isnan(x)])
    if len(v) < 8:
        return None
    return round(max(floor, floor_to(np.percentile(v, 5) - margin, step)), 2)

"""breath.py（句首／句尾吸氣偵測與裁切）的測試：python3 tests_breath.py
  * 合成訊號：句首吸氣（低位準雜訊）會被偵測並在谷中心裁掉；清擦音起音（位準高、短）不誤判；吸氣緊貼語音（沒有谷）→ 偵測到但裁不乾淨（untrimmable）；句尾吸氣；太短的音檔；trim_ref 收緊頭尾
  * 真實資料回歸（有 /tmp/seo-journey-audio/voice-clone-pilot 才跑）：用 Gemini 聽審報告的標註（breath_labels.json）驗證召回 ≥ 0.8、誤報 ≤ 0.1，且裁切點離有聲起點至少 30 ms
"""

import json
import os
import sys
from pathlib import Path

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import breath  # noqa: E402

SR = 24000
rng = np.random.default_rng(5)
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


def speech(sec=1.0, f0=200, amp=0.3):
    t = np.arange(int(SR * sec)) / SR
    w = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in (1, 2, 3, 4)) / 2
    env = np.minimum(1, np.minimum(t / 0.02, (sec - t) / 0.02))
    return (amp * w * env).astype(np.float32)


def noise(sec, amp):
    return (amp * rng.standard_normal(int(SR * sec))).astype(np.float32)


def sil(sec):
    return np.zeros(int(SR * sec), dtype=np.float32)


s = speech()
clean = np.concatenate([sil(0.03), s, sil(0.08)])
r = breath.scan(clean, SR)
check(r["ok"] and not r["lead"]["breath"] and not r["tail"]["breath"], f"乾淨的不誤判：{r['lead']} {r['tail']}")
w = np.concatenate([noise(0.35, 0.006), sil(0.08), s, sil(0.05)])
r = breath.scan(w, SR)
check(r["lead"]["breath"] and r["lead"]["trimmable"] and 0.35 < r["lead"]["cut_s"] < 0.45 and r["lead"]["run_ms"] >= 300, f"句首吸氣：{r['lead']}")
out, info = breath.strip(w, SR)
check(len(out) < len(w) - int(0.3 * SR) and info["lead"]["trimmed"] > 0.35 and not info["breath_left"], f"裁掉：{len(w) / SR:.2f}→{len(out) / SR:.2f}s {info['lead']}")
check(not breath.scan(out, SR)["lead"]["breath"], "裁完再掃沒有吸氣")
check(abs(out[: int(0.004 * SR)]).max() < 0.02 and abs(out[-3:]).max() < 0.2, "淡入")
# 清擦音起音：短（100 ms）、位準接近語音（−10 dB）→ 不是吸氣
w = np.concatenate([noise(0.1, 0.07), s])
check(not breath.scan(w, SR)["lead"]["breath"], "清擦音起音不誤判")
# 吸氣緊貼語音、沒有谷 → 偵測到但裁不乾淨
w = np.concatenate([noise(0.35, 0.004), noise(0.04, 0.009), s])
r = breath.scan(w, SR)
out, info = breath.strip(w, SR)
check(r["lead"]["breath"] and r["lead"]["cut_s"] is None and info["breath_left"] and len(out) == len(w), f"沒有谷＝裁不乾淨：{r['lead']}")
# 句尾吸氣
w = np.concatenate([sil(0.02), s, sil(0.1), noise(0.4, 0.006)])
r = breath.scan(w, SR)
out, info = breath.strip(w, SR)
check(r["tail"]["breath"] and r["tail"]["trimmable"] and len(out) < len(w) - int(0.3 * SR) and info["tail"]["trimmed"] > 0.3, f"句尾吸氣：{r['tail']}")
# 太短／沒有有聲段
check(not breath.scan(np.zeros(100, dtype=np.float32), SR)["ok"] and not breath.scan(noise(1.0, 0.01), SR)["ok"], "太短／沒有有聲段 → ok=False")
o, i = breath.strip(noise(1.0, 0.01), SR)
check(len(o) == SR and i["breath_left"] is False, "沒有有聲段原樣回傳")
# trim_ref：尾端 0.5 秒靜音收到 60 ms
w = np.concatenate([sil(0.2), s, sil(0.5)])
t, info = breath.trim_ref(w, SR)
check(abs(len(t) / SR - (1.0 + 0.02 + 0.06)) < 0.06 and info["tight"][0] > 0.1 and info["tight"][1] > 0.3, f"trim_ref：{len(w) / SR:.2f}→{len(t) / SR:.2f}s {info['tight']}")
# 真實資料回歸
PILOT = Path("/tmp/seo-journey-audio/voice-clone-pilot/work/clone_pilot")
if (PILOT / "wav").exists():
    import eval_breath

    res = eval_breath.scan_dir(str(PILOT / "wav"))
    ev = eval_breath.evaluate(res, json.loads(Path(HERE, "breath_labels.json").read_text(encoding="utf-8")))
    check(len(res) == 216 and ev["recall"] >= 0.8 and ev["false_positive_rate"] <= 0.1 and not ev["untrimmable_among_flagged"] and ev["cut_margin_s"]["min"] >= 0.03 - 1e-6, f"真實資料：{ {k: v for k, v in ev.items() if k in ('recall', 'false_positive_rate', 'flagged_total', 'cut_margin_s')} }")
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

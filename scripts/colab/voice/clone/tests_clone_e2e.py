"""複製模式試產「本機收尾」的端到端測試：用合成的 VM 輸出（正弦波 wav、隨機嵌入）跑 analyze_pilot.py → build_page_clone.py，確認：
  * analysis.json／analysis.md 產生、每個聲音都有統計
  * 試聽頁是單一 HTML：所有 mp3 以 base64 內嵌、沒有相對路徑、每個角色一區且最上方是錨點、每句有「舊版」與新版候選並排、標了 CER／F0／相似度
需要 ffmpeg／ffprobe 與 numpy／soundfile（約 1 分鐘）：python3 tests_clone_e2e.py
"""

import json
import os
import re
import subprocess
import sys
import tempfile

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


rng = np.random.default_rng(7)
plan = json.load(open(os.path.join(HERE, "pilot_plan.json"), encoding="utf-8"))
voices = sorted({l["voice"] for l in plan["lines"]})
D = 192
anchors = {v: rng.normal(0, 1, D) for v in voices}
encs = ["campplus", "ecapa", "wavlm"]
work = tempfile.mkdtemp()
out = tempfile.mkdtemp()
NC = 2
takes, rows_new, embs_new = [], [], {e: [] for e in encs}
for l in plan["lines"]:
    sc, key = l["id"].split("/")
    os.makedirs(f"{work}/wav/{sc}", exist_ok=True)
    for c in range(NC):
        t = np.arange(int(24000 * 0.5)) / 24000
        sf.write(f"{work}/wav/{sc}/{key}__c{c}.wav", (0.3 * np.sin(2 * np.pi * (200 + 10 * c) * t)).astype(np.float32), 24000, subtype="PCM_16")
        e = anchors[l["voice"]] + rng.normal(0, 0.4, D)
        sims = {k: round(float(np.dot(e, anchors[l["voice"]]) / (np.linalg.norm(e) * np.linalg.norm(anchors[l["voice"]]))), 4) for k in encs}
        takes.append({"id": l["id"], "cand": c, "voice": l["voice"], "temp": [0.9, 0.9, 0.7][c], "passed": c == 0, "fails": [] if c == 0 else ["f0_high"], "cer": 0.0, "cer_char": 0.0, "f0_median_hz": 200.0 + 10 * c, "duration_s": 0.5,
                      "sims": sims, "asr_text": "測試", "text_tts": "测试", "sample_rate": 24000})
        rows_new.append({"id": l["id"], "cand": c, "voice": l["voice"]})
        for k in encs:
            embs_new[k].append(e)
old_rows = [{"id": l["id"], "voice": l["voice"], "duration_s": 2.0, "f0": 200.0} for l in plan["lines"]] + [{"id": f"x/{v}{i}", "voice": v, "duration_s": 2.0, "f0": 190.0} for v in voices for i in range(6)]
embs_old = {k: np.stack([anchors[r["voice"]] + rng.normal(0, 0.9, D) for r in old_rows]).astype(np.float32) for k in encs}
np.savez(f"{work}/embs_new.npz", rows=np.array(json.dumps(rows_new)), **{k: np.stack(v).astype(np.float32) for k, v in embs_new.items()})
np.savez(f"{work}/embs_old.npz", rows=np.array(json.dumps(old_rows)), **embs_old)
np.savez(f"{work}/anchors.npz", voices=np.array(json.dumps(voices)), **{k: np.stack([anchors[v] for v in voices]).astype(np.float32) for k in encs})
open(f"{work}/takes.jsonl", "w", encoding="utf-8").write("\n".join(json.dumps(t, ensure_ascii=False) for t in takes))
json.dump({"primary_encoder": "campplus", "gpu": "NVIDIA L4", "precision": "bfloat16", "takes": len(takes)}, open(f"{work}/report.json", "w"))
json.dump({v: {"ref_text": "x", "asr_text": "x", "cer_pinyin": 0.0, "sv_lang": "zh", "f0_median_hz": 200.0} for v in voices}, open(f"{work}/refs_check.json", "w"))

r = subprocess.run([sys.executable, os.path.join(HERE, "analyze_pilot.py"), "--work", work, "--out", out, "--hardware", "L4", "--cu-used", "0.8"], capture_output=True, text=True)
check(r.returncode == 0, "analyze_pilot：" + r.stderr[-500:])
ana = json.load(open(f"{out}/analysis.json", encoding="utf-8"))
check(set(ana["consistency"]["campplus"]["new_all"]["per_voice"]) == set(voices), "每個聲音都有統計")
check(os.path.exists(f"{out}/analysis.md") and "編碼器強度" in open(f"{out}/analysis.md", encoding="utf-8").read(), "analysis.md")
r = subprocess.run([sys.executable, os.path.join(HERE, "build_page_clone.py"), "--work", work, "--out", out, "--analysis", f"{out}/analysis.json"], capture_output=True, text=True)
check(r.returncode == 0, "build_page_clone：" + (r.stdout + r.stderr)[-800:])
page = open(f"{out}/index_單檔版.html", encoding="utf-8").read()
check(page.count("<audio") == len(voices) + len(plan["lines"]) + len(takes), f"audio 數量：{page.count('<audio')}")
check(not re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page), "沒有相對路徑")
check(all(f"id='v-{v}'" in page for v in voices) and page.count("你選定的那段錄音") >= len(voices), "每個角色一區、最上方是錨點")
check(page.count("舊版（目前上線）") == len(plan["lines"]) and "CER(拼音)" in page and "相似度 campplus" in page, "舊版與新版並排、標註 CER／相似度")
check(len(page.encode("utf-8")) < 15_000_000, f"頁面大小 {len(page) / 1e6:.1f} MB")
print(f"頁面 {len(page.encode('utf-8')) / 1e6:.2f} MB（合成資料 {NC} 候選／句）")
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

"""finalize_produce.py 的本機測試（需要 ffmpeg、numpy、soundfile）：python3 tests_finalize.py
用假的 raw 資料夾（一句通過、一句全失敗但有保留版、一句全失敗且屬硬失敗、一句沒有保留版）加上真正的 pins.json，檢查：
pin 直接採用（響度在 −17.5～−16.0 LUFS、TP ≤ −2）、失敗版頂替並標記 needs_review、硬失敗／沒有保留版 → 不配音、manifest 格式、review_flags.json。
"""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
lines = json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]
L = {f"{l['sceneId']}/{l['key']}": l for l in lines}
ARCH_PINS = HERE.parent / "archive" / "pins_r4-r7_old_design_voice.json"  # 舊設計模式的 26 個 pin（已封存）：當 finalize 的 pin 功能測試資料
ARCH_DIR = HERE.parent / "archive" / "pins_mp3_old_design_voice"
pins = {k: v for k, v in json.loads(ARCH_PINS.read_text(encoding="utf-8")).items() if not k.startswith("_")}
ids = [i for i in L if i not in pins]
ok_id, nr_id, hard_id, none_id = ids[0], ids[1], ids[2], ids[3]
td = Path(tempfile.mkdtemp())
raw, pub = td / "work" / "raw", td / "pub"
bad = 0


def check(c, msg):
    global bad
    if not c:
        bad += 1
        print("FAIL", msg)


def sidecar(lid, status, **extra):
    ln = L[lid]
    sc, key = lid.split("/")
    d = {"id": lid, "scene": sc, "key": key, "speaker": ln["speaker"], "npc": ln.get("name"), "voice": "x", "voice_text": ln["voiceText"], "status": status, "attempts": 3, "metrics": {"asr_text": "x", "english_warn": [{"token": "SEO", "heard": ""}], "tail_la_as_le": True}}
    d.update(extra)
    return d


def put(sub, lid, d, wav=None):
    sc, key = lid.split("/")
    p = raw / sub / sc
    p.mkdir(parents=True, exist_ok=True)
    (p / f"{key}.json").write_text(json.dumps(d), encoding="utf-8")
    if wav:
        t = np.arange(24000 * 2) / 24000
        sf.write(p / f"{key}.wav", 0.3 * np.sin(2 * np.pi * 220 * t) * np.hanning(len(t)), 24000)


def review(lid, kept):
    sc, key = lid.split("/")
    p = raw / "review" / sc
    p.mkdir(parents=True, exist_ok=True)
    for k in kept:
        shutil.copy(ARCH_DIR / "w1__784e070e9823.mp3", p / k["file"])
    (p / f"{key}.json").write_text(json.dumps({"id": lid, "kept": kept}), encoding="utf-8")


put("wav", ok_id, sidecar(ok_id, "done"), wav=True)
put("failed", nr_id, sidecar(nr_id, "failed"))
review(nr_id, [{"file": f"{nr_id.split('/')[1]}__f1.mp3", "fails": ["f0_high"], "cer": 0.05, "f0": 340, "asr_text": "近似"}])
put("failed", hard_id, sidecar(hard_id, "failed"))
review(hard_id, [{"file": f"{hard_id.split('/')[1]}__f1.mp3", "fails": ["yue"], "cer": 0.0, "f0": 200, "asr_text": "粵"}])
put("failed", none_id, sidecar(none_id, "failed"))
r = subprocess.run([sys.executable, str(HERE / "finalize_produce.py"), "--raw", str(raw), "--public", str(pub), "--pins", str(ARCH_PINS), "--pins-dir", str(ARCH_DIR), "--summary", str(td / "sum.json"), "--flags-out", str(td / "flags.json")], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-500:])
man = json.loads((pub / "manifest.json").read_text(encoding="utf-8"))
flags = json.loads((td / "flags.json").read_text(encoding="utf-8"))
sm = json.loads((td / "sum.json").read_text(encoding="utf-8"))
for pid in pins:
    check(pid in man and man[pid]["src"] == f"/audio/voice/{pid}.mp3" and (pub / f"{pid}.mp3").exists(), f"pin {pid} 進 manifest")
check(ok_id in man and nr_id in man and hard_id not in man and none_id not in man, f"manifest：{sorted(man)}")
check({x["id"] for x in flags["needs_review"]} == {nr_id} and {x["id"] for x in flags["unvoiced"]} == {hard_id, none_id}, flags)
check(len(flags["pinned"]) == len(pins) and [x["id"] for x in flags["english_warn"]] == [ok_id] and [x["id"] for x in flags["tail_la_as_le"]] == [ok_id], flags)
check(sm["counts"] == {"passed": 1, "pinned": len(pins), "needs_review": 1, "unvoiced": 2, "pending": 798 - 1 - len(pins) - 3} and sm["keys_verified"] == "798/798", sm["counts"])
check(sm["out_of_range"] == [] and sm["true_peak_max_dbtp"] <= -2.0 and -17.5 <= sm["lufs_min"] and sm["lufs_max"] <= -16.0, (sm["lufs_min"], sm["lufs_max"], sm["true_peak_max_dbtp"]))
for v in man.values():
    check(set(v) == {"src", "duration"} and v["duration"] > 0, v)
# 再跑一次：全部走快取跳過，結果相同
r2 = subprocess.run([sys.executable, str(HERE / "finalize_produce.py"), "--raw", str(raw), "--public", str(pub), "--pins", str(ARCH_PINS), "--pins-dir", str(ARCH_DIR), "--summary", str(td / "sum2.json"), "--flags-out", str(td / "flags2.json")], capture_output=True, text=True)
sm2 = json.loads((td / "sum2.json").read_text(encoding="utf-8"))
check(r2.returncode == 0 and sm2["this_run_converted"] == 0 and sm2["mp3_total"] == sm["mp3_total"], sm2)
# --no-pins／--no-fallback（驗證集模式）
pub3 = td / "pub3"
r3 = subprocess.run([sys.executable, str(HERE / "finalize_produce.py"), "--raw", str(raw), "--public", str(pub3), "--no-pins", "--no-fallback", "--summary", str(td / "sum3.json"), "--flags-out", str(td / "flags3.json")], capture_output=True, text=True)
man3 = json.loads((pub3 / "manifest.json").read_text(encoding="utf-8"))
check(r3.returncode == 0 and set(man3) == {ok_id}, set(man3))
print("OK" if not bad else f"{bad} 個失敗")
shutil.rmtree(td, ignore_errors=True)
sys.exit(1 if bad else 0)

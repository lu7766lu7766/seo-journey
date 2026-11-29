"""pilot_clone.py 的整段流程用假 TTS／假評測器在本機跑一遍（不需 GPU、torch、模型）：python3 tests_pilot_fake.py
目的：在花 CU 之前抓出流程裡的程式錯誤——選句→build_items→參考音檔核對→3 輪生成→逐個評測→codec 往返嵌入→舊成品 798 句嵌入→報告→打包，
並用這份輸出直接餵 analyze_pilot.py，確認 VM 端寫的檔案格式與本機分析讀的一致。需要 ffmpeg、numpy、soundfile、librosa 以外的都不需要（yin_f0 換成假的）。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE = os.path.abspath(os.path.join(HERE, ".."))
REPO = os.path.abspath(os.path.join(VOICE, "..", "..", ".."))
OUT = tempfile.mkdtemp()
os.environ["PILOT_OUT"] = os.path.join(OUT, "clone_pilot")
os.environ["PILOT_OLD_DIR"] = os.path.join(REPO, "public/audio/voice")
os.environ["PILOT_STOP"] = os.path.join(OUT, "no-such-STOP")
sys.path.insert(0, HERE)
for d in (os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
    sys.path.insert(0, d)
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


# ---- 假 torch：pilot_clone.main 只用到 cuda.mem_get_info／get_device_name
fake_torch = types.SimpleNamespace(cuda=types.SimpleNamespace(mem_get_info=lambda: (20e9, 24e9), get_device_name=lambda i: "FAKE L4", OutOfMemoryError=Exception, empty_cache=lambda: None))
sys.modules["torch"] = fake_torch
import pilot_clone as P  # noqa: E402

ENC = ["wavlm", "campplus", "ecapa"]
rng = np.random.default_rng(3)
state = {"anchors": {}}


def vec(seed):
    v = np.random.default_rng(seed).normal(0, 1, 64)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeTTS:
    precision, fallback_fp32 = "bfloat16", False

    def __init__(self, refs):
        self.refs, self.calls = refs, []

    def batch(self, items, lang, seed):
        self.calls.append((len(items), items[0]["temp"], len({i["voice"] for i in items})))
        assert all(i["voice"] in self.refs and i["instruct"] is None for i in items)
        t = np.arange(12000) / 24000
        return [(0.3 * np.sin(2 * np.pi * 220 * t).astype(np.float32), 24000) for _ in items]


class FakeEval:
    def __init__(self, use_whisper=False, primary=None):
        self.encoders, self.primary = ENC, "campplus"
        self.extra = types.SimpleNamespace(names=["campplus", "ecapa"], errors={})
        self.anchor_embs = {}
        self.measured = 0

    @staticmethod
    def to16k(w, sr):
        return np.interp(np.linspace(0, len(w) - 1, int(len(w) * 16000 / sr)), np.arange(len(w)), w).astype(np.float32)

    def embed_all(self, w16):
        s = int(abs(float(np.sum(w16[:100]))) * 1000) % 1000
        return {n: vec(s + k) for k, n in enumerate(ENC)}

    def load_ref_anchors(self, refs):
        self.anchor_embs = {n: {v: vec(i * 7 + k) for i, v in enumerate(sorted(refs))} for k, n in enumerate(ENC)}

    def sims_all(self, voice, embs):
        return {n: round(float(np.dot(self.anchor_embs[n][voice], e)), 4) for n, e in embs.items() if e is not None}

    def measure(self, wav, sr, ref_text, voice_id=None, lead_ignore=False):
        self.measured += 1
        return {"duration_s": len(wav) / sr, "chars_per_s": 4.0, "asr_text": ref_text, "cer": 0.0, "cer_char": 0.0, "cer_edge": 0, "english_warn": [], "lead_interj": "", "tail_la_as_le": False, "equiv_applied": [], "lang_top": None, "yue_prob": 0.0, "zh_prob": 0.0,
                "sv_lang": "zh", "sv_event": None, "sv_emotion": "NEUTRAL", "sv_text": ref_text, "f0_median_hz": 220.0, "f0_pyin_hz": 220.0, "voiced_frames": 30, "first_token_s": 0.1, "onset_s": 0.05, "lead_asr_s": 0.05, "lead_pyin_s": None, "lead_s": 0.05,
                "tail_ratio": 0.1, "anchor_sim": 0.9, "_hyp_norm": "x", "_emb": vec(1)}


P.CloneTTS, P.CloneEvaluator = FakeTTS, FakeEval
P.yin_f0 = lambda w16: 200.0 + float(len(w16) % 17)
from r3_common import gate as real_gate  # noqa: E402
import r3_common  # noqa: E402

orig_load = r3_common.load_json


def load_json_any(name):
    for d in (HERE, os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return json.load(open(p, encoding="utf-8"))
    return orig_load(name)


P.load_json = load_json_any
os.makedirs(os.environ["PILOT_OUT"], exist_ok=True)
P.main()
P.pack()

out = os.environ["PILOT_OUT"]
plan = json.load(open(os.path.join(HERE, "pilot_plan.json"), encoding="utf-8"))
takes = [json.loads(l) for l in open(f"{out}/takes.jsonl", encoding="utf-8")]
check(len(takes) == len(plan["lines"]) * 3, f"216 個候選：{len(takes)}")
check(all(os.path.exists(f"{out}/wav/{t['id'].split('/')[0]}/{t['id'].split('/')[1]}__c{t['cand']}.wav") for t in takes), "每個候選都有 wav")
check({t["temp"] for t in takes} == {0.9, 0.7} and all(t["temp"] == [0.9, 0.9, 0.7][t["cand"]] for t in takes), "溫度 0.9／0.9／0.7")
check(all(set(t["sims"]) == set(ENC) for t in takes) and "_emb" not in takes[0] and "_hyp_norm" not in takes[0], "sims 三個編碼器、沒有內部欄位")
rep = json.load(open(f"{out}/report.json", encoding="utf-8"))
check(rep["takes"] == 216 and not rep["stopped_early"] and rep["old_audio"] == 798 and rep["primary_encoder"] == "campplus", f"報告：{rep['takes']} {rep['old_audio']}")
rc = json.load(open(f"{out}/refs_check.json", encoding="utf-8"))
check(sorted(rc) == sorted(json.load(open(os.path.join(HERE, "refs.json"), encoding="utf-8"))["voices"]) and all("transcript_ok" in v for v in rc.values()), "refs_check")
z = np.load(f"{out}/embs_old.npz")
check(z["campplus"].shape[0] == 798 and len(json.loads(str(z["rows"]))) == 798, "舊成品 798 句嵌入")
z = np.load(f"{out}/embs_new.npz")
check(z["ecapa"].shape[0] == 216 and len(json.loads(str(z["rows"]))) == 216, "新候選 216 個嵌入")
check(os.path.exists(out + ".tar"), "打包 tar")
# STOP 檔：第一批前就停 → 不生成，但仍輸出報告與舊成品嵌入
os.environ["PILOT_OUT"] = os.path.join(OUT, "stop_pilot")
P.OUT = os.environ["PILOT_OUT"]
open(P.STOP_FILE, "w").close()
os.makedirs(P.OUT, exist_ok=True)
P.main()
r2 = json.load(open(f"{P.OUT}/report.json", encoding="utf-8"))
check(r2["stopped_early"] and r2["takes"] == 0 and r2["old_audio"] == 798, f"STOP：{r2['takes']}／{r2['stopped_early']}")
os.remove(P.STOP_FILE)

# ---- VM 端輸出 → 本機分析
r = subprocess.run([sys.executable, os.path.join(HERE, "analyze_pilot.py"), "--work", out, "--out", os.path.join(OUT, "ana"), "--hardware", "FAKE", "--cu-used", "0"], capture_output=True, text=True)
check(r.returncode == 0, "analyze_pilot 吃得下 VM 端輸出：" + (r.stderr or r.stdout)[-600:])
shutil.rmtree(OUT, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

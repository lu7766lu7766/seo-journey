"""ab_clone.py → analyze_ab.py → build_page_ab.py 的整段流程用假 TTS／假評測器在本機跑一遍（不需 GPU、torch、模型）：python3 tests_ab_fake.py
@cur 的候選用第一階段試產的真實輸出（/tmp/seo-journey-audio/voice-clone-pilot/work/clone_pilot；不存在就跳過整支測試）。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE = os.path.abspath(os.path.join(HERE, ".."))
REPO = os.path.abspath(os.path.join(VOICE, "..", "..", ".."))
PILOT = "/tmp/seo-journey-audio/voice-clone-pilot/work/clone_pilot"
if not os.path.exists(PILOT + "/takes.jsonl"):
    print("SKIP（沒有第一階段試產輸出）")
    sys.exit(0)
OUT = tempfile.mkdtemp()
os.environ["AB_OUT"] = os.path.join(OUT, "clone_ab")
os.environ["AB_STOP"] = os.path.join(OUT, "no-such-STOP")
sys.path.insert(0, HERE)
for d in (os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
    sys.path.insert(0, d)
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


sys.modules["torch"] = types.SimpleNamespace(cuda=types.SimpleNamespace(mem_get_info=lambda: (20e9, 24e9), get_device_name=lambda i: "FAKE L4", OutOfMemoryError=Exception, empty_cache=lambda: None))
import ab_clone as AB  # noqa: E402
import r3_common  # noqa: E402

ENC = ["wavlm", "campplus", "ecapa"]


def vec(seed, d=64):
    v = np.random.default_rng(seed).normal(0, 1, d)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeTTS:
    precision, fallback_fp32 = "bfloat16", False
    calls = []

    def __init__(self, refs):
        self.refs = refs

    def batch(self, items, lang, seed):
        FakeTTS.calls.append((items[0]["voice"], items[0]["temp"], len(items)))
        assert all(i["voice"] in self.refs and "@cur" not in i["voice"] and i["instruct"] is None for i in items), "@cur 不該生成"
        rng = np.random.default_rng(seed)
        t = np.arange(14000) / 24000
        out = []
        for i in items:
            w = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
            if rng.random() < 0.5:  # 一半的候選句首加 0.3 秒吸氣（雜訊），測 strip
                n = int(0.3 * 24000)
                w = np.concatenate([(0.006 * rng.standard_normal(n)).astype(np.float32), np.zeros(int(0.06 * 24000), dtype=np.float32), w])
            out.append((w, 24000))
        return out


class FakeEval:
    def __init__(self, use_whisper=False, primary=None):
        self.encoders, self.primary = ENC, "campplus"
        self.extra = types.SimpleNamespace(names=["campplus", "ecapa"], errors={})
        self.anchor_embs = {}

    def embed_all(self, w16):
        s = int(abs(float(np.sum(w16[:100]))) * 1000) % 1000
        return {n: vec(s + k, 192 if n == "campplus" else 64) for k, n in enumerate(ENC)}

    def load_ref_anchors(self, refs):
        self.anchor_embs = {n: {v: vec(i * 7 + k, 192 if n == "campplus" else 64) for i, v in enumerate(sorted(refs))} for k, n in enumerate(ENC)}

    def sims_all(self, key, embs):
        return {n: round(float(np.dot(self.anchor_embs[n][key], e)), 4) for n, e in embs.items() if e is not None}

    def measure(self, wav, sr, ref_text, voice_id=None, lead_ignore=False):
        return {"duration_s": len(wav) / sr, "chars_per_s": 4.0, "asr_text": ref_text, "cer": 0.0, "cer_char": 0.0, "cer_edge": 0, "english_warn": [], "lead_interj": "", "tail_la_as_le": False, "equiv_applied": [], "lang_top": None, "yue_prob": 0.0, "zh_prob": 0.0,
                "sv_lang": "zh", "sv_event": None, "sv_emotion": "NEUTRAL", "sv_text": ref_text, "f0_median_hz": 220.0, "f0_pyin_hz": 220.0, "voiced_frames": 30, "first_token_s": 0.1, "onset_s": 0.05, "lead_asr_s": 0.05, "lead_pyin_s": None, "lead_s": 0.05,
                "tail_ratio": 0.1, "anchor_sim": 0.9, "_hyp_norm": "x", "_emb": vec(1)}


AB.CloneTTS, AB.CloneEvaluator = FakeTTS, FakeEval
orig = r3_common.load_json


def load_json_any(name):
    for d in (HERE, os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return json.load(open(p, encoding="utf-8"))
    return orig(name)


AB.load_json = load_json_any
AB.P.check_refs = lambda ev, refs: {a: {"ref_text": r["text"], "asr_text": r["text"], "cer_pinyin": 0.0, "cer_char": 0.0, "sv_lang": "zh", "sv_text": "", "sv_event": None, "f0_median_hz": 200.0, "duration_s": 3.0, "transcript_ok": True} for a, r in refs.items()}
os.makedirs(os.environ["AB_OUT"], exist_ok=True)
AB.main()
AB.pack()
out = os.environ["AB_OUT"]
plan = json.load(open(os.path.join(HERE, "ab_plan.json"), encoding="utf-8"))
takes = [json.loads(l) for l in open(f"{out}/takes.jsonl", encoding="utf-8")]
expected = sum(len([a for a in plan["arms"][l["voice"]] if not a.endswith("@cur")]) for l in plan["lines"]) * 2
check(len(takes) == expected == 140, f"候選數 {len(takes)}／{expected}")
check(all(t["arm"] in plan["arms"][t["voice"]] and not t["arm"].endswith("@cur") for t in takes), "只有新 arm")
check({t["temp"] for t in takes} == {0.9, 0.7} and all(set(t["sims_ref"]) == set(ENC) and set(t["sims_cur"]) == set(ENC) for t in takes), "溫度與相似度")
trimmed = [t for t in takes if t["breath"]["lead"]["trimmed"]]
check(trimmed and all(t["breath"]["lead"]["breath"] and not t["breath_left"] if "breath_left" in t else True for t in trimmed), f"假吸氣被偵測並裁掉：{len(trimmed)}／140")
check(all(0.55 < t["duration_s"] < 0.66 for t in takes if t["breath"]["lead"]["trimmed"]), "裁掉後只剩語音長度")
rc = json.load(open(f"{out}/refs_check.json", encoding="utf-8"))
check(set(rc) == set(json.load(open(os.path.join(HERE, "ab_refs.json"), encoding="utf-8"))["arms"]), f"refs_check 涵蓋所有 arm：{sorted(rc)}")
check(all("breath" in v for v in rc.values()), "參考音檔也掃了吸氣")
check(os.path.exists(out + ".tar") and json.load(open(f"{out}/report.json"))["takes"] == 140, "報告與打包")
r = subprocess.run([sys.executable, os.path.join(HERE, "analyze_ab.py"), "--pilot", PILOT, "--ab", out, "--out", os.path.join(OUT, "ab_out"), "--cu-used", "0"], capture_output=True, text=True)
check(r.returncode == 0, "analyze_ab：" + (r.stderr or r.stdout)[-800:])
ana = json.load(open(os.path.join(OUT, "ab_out", "analysis_ab.json"), encoding="utf-8"))
arms = {a for v in ana["voices"].values() for a in v["arms"]}
check(arms == {a for ar in plan["arms"].values() for a in ar}, f"分析涵蓋所有 arm：{sorted(arms)}")
check(ana["voices"]["mirai_A"]["arms"]["mirai_A@cur"]["n"] == 16 and ana["voices"]["mirai_A"]["arms"]["mirai_A@alt1"]["n"] == 16, "mirai 每個 arm 8 句 × 2")
r = subprocess.run([sys.executable, os.path.join(HERE, "build_page_ab.py"), "--pilot", PILOT, "--ab", out, "--out", os.path.join(OUT, "ab_out"), "--analysis", os.path.join(OUT, "ab_out", "analysis_ab.json")], capture_output=True, text=True)
check(r.returncode == 0, "build_page_ab：" + (r.stdout + r.stderr)[-800:])
page = open(os.path.join(OUT, "ab_out", "index_單檔版.html"), encoding="utf-8").read()
n_arm_cells = sum(len(plan["arms"][l["voice"]]) * 2 for l in plan["lines"])
n_refs = sum(len(a) for a in plan["arms"].values())
check(page.count("<audio") == len(plan["lines"]) + n_arm_cells + n_refs, f"audio 數量 {page.count('<audio')}：{len(plan['lines'])} + {n_arm_cells} + {n_refs}")
check(not re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page), "沒有相對路徑")
check(all(f"id='v-{v}'" in page for v in ("hare_D", "mirai_A", "kuro_A", "npc_boy_A", "npc_woman_A", "rin_A")) and "你的選擇" in page and "舊版成品（目前上線）" in page and page.count("要比較") + page.count("還像") >= 3, "每角色一區、開頭說明、選擇表")
print(f"頁面 {len(page.encode('utf-8')) / 1e6:.2f} MB")
shutil.rmtree(OUT, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

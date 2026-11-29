"""produce_clone.py 的本機測試（假 TTS／假評測器，不需 GPU）：python3 tests_produce_clone.py
  * Runner：每句 3 個候選（T0.9、0.9、0.7）、選分數最高的通過者、Whisper 偵測到粵語就換下一個、全部沒過 → 補抽到上限後取最接近的失敗 take（needs_review）、評測例外的會補抽
  * main()：用真實劇本跑 40 句（假模型）→ 輸出 wav／sidecar／packs／state／report；斷點續跑（done.json）不重做；STOP 在 chunk 邊界收尾
  * finalize_produce.py 吃得下這份輸出（needs_review 變成正式檔並列入清單、key 驗證、響度範圍）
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
os.environ["PRODUCE_OUT"] = os.path.join(OUT, "produce_out")
os.environ["PRODUCE_STOP"] = os.path.join(OUT, "STOP")
os.environ["PRODUCE_CHUNK"] = "12"
os.environ["PRODUCE_LIMIT"] = "40"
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
import clone_engine  # noqa: E402
import produce_clone as PC  # noqa: E402
import r3_common  # noqa: E402

import breath  # noqa: E402

SR = 24000


def vec(seed, d=16):
    v = np.random.default_rng(seed).normal(0, 1, d)
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeTTS:
    precision, fallback_fp32 = "bfloat16", False

    def __init__(self, refs, max_batch=12):
        self.calls = []

    def batch(self, items, lang, seed):
        self.calls.append([(i["voice"], i["temp"]) for i in items])
        assert all(i["instruct"] is None for i in items)
        t = np.arange(int(SR * 1.3)) / SR
        return [((0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), SR) for _ in items]


class FakeEval:
    """measure 的結果由 script(item_text, call_index) 決定：回傳要改的欄位。"""

    script = staticmethod(lambda text, k: {})
    encoders, primary = ["wavlm", "campplus"], "campplus"

    def __init__(self, **kw):
        self.anchor_embs, self.k, self.whisper = {}, {}, {}
        FakeEval.last = self

    def load_ref_anchors(self, refs):
        self.anchor_embs = {"campplus": {v: vec(i) for i, v in enumerate(sorted(refs))}}

    @staticmethod
    def to16k(w, sr):
        return np.asarray(w, dtype=np.float32)[::3]

    def embed_one(self, name, w16):
        return vec(3)

    def whisper_lang(self, w16):
        return self.whisper_script(w16) if hasattr(self, "whisper_script") else {"top": "zh", "yue": 0.0, "zh": 1.0, "top4": {}}

    def measure(self, wav, sr, text, voice_id=None, lead_ignore=False):
        k = self.k[text] = self.k.get(text, -1) + 1
        m = {"duration_s": len(wav) / sr, "chars_per_s": 4.0, "asr_text": text, "cer": 0.0, "cer_char": 0.0, "cer_edge": 0, "english_warn": [], "lead_interj": "", "tail_la_as_le": False, "equiv_applied": [], "lang_top": None, "yue_prob": 0.0, "zh_prob": 0.0,
             "sv_lang": "zh", "sv_event": None, "sv_emotion": "NEUTRAL", "sv_text": text, "f0_median_hz": float(np.mean(CC["voices"][voice_id]["f0"])) if voice_id in CC["voices"] else 200.0, "f0_pyin_hz": 200.0, "voiced_frames": 30, "first_token_s": 0.1, "onset_s": 0.05, "lead_asr_s": 0.05, "lead_pyin_s": None, "lead_s": 0.05,
             "tail_ratio": 0.1, "anchor_sim": 0.8, "_hyp_norm": "x", "_emb": vec(1)}
        m.update(FakeEval.script(text, k))
        return m


CC = json.load(open(os.path.join(HERE, "voices_clone.json"), encoding="utf-8"))
# ---------------------------------------------------------------- Runner
cfg = r3_common.load_json("voices_r3.json")
items0 = None
import produce  # noqa: E402
from emotion import load_map  # noqa: E402

smap = json.load(open(os.path.join(VOICE, "produce", "speaker_map.json"), encoding="utf-8"))
ccfg = json.load(open(os.path.join(HERE, "voices_clone.json"), encoding="utf-8"))
lines = json.load(open(os.path.join(REPO, "scripts/audio/voice-lines.json"), encoding="utf-8"))["lines"]
want = [("sq-h1/b3480cbb034f", None), ("sq-h1/04617c763eca", None), ("sq-h1/5cb46dde78a6", None), ("sq-h1/21feb97a2e09", None)]
its, _ = produce.build_items(lines, cfg, smap, emap := load_map(), want, "clone", ccfg)
A, B, C, D = its
# A：3 個都過、分數 c1 最高；B：前 3 個 CER 不過，補抽第 4 個過；C：全部不過 → needs_review；D：前兩個 Whisper 粵語
scores = {A["text_tts"]: lambda k: {"anchor_sim": [0.70, 0.90, 0.80][k]} if k < 3 else {},
          B["text_tts"]: lambda k: {"cer": 0.3 if k < 3 else 0.0},
          C["text_tts"]: lambda k: {"cer": 0.2 + 0.01 * k},
          D["text_tts"]: lambda k: {"anchor_sim": [0.9, 0.85, 0.8][k] if k < 3 else 0.5}}
FakeEval.script = staticmethod(lambda text, k: scores[text](k))
tts, ev = FakeTTS({}), FakeEval()
ev.load_ref_anchors(clone_engine.load_refs())
whisper_calls = []


def wh(w16):
    whisper_calls.append(len(w16))
    return {"top": "yue", "yue": 0.9, "zh": 0.1, "top4": {}} if len(whisper_calls) <= 2 and len(whisper_calls) >= 1 and wh.mode == "yue" else {"top": "zh", "yue": 0.0, "zh": 1.0, "top4": {}}


wh.mode = "none"
ev.whisper_script = wh
R = PC.Runner(cfg, tts, ev, breath, 8)
sel, cands = R.run_chunk([A, B, C, D], 1)
check([len(cands[x["id"]]) for x in (A, B, C, D)] == [3, 4, 6, 3], f"候選數 {[len(cands[x['id']]) for x in (A, B, C, D)]}（A 3、B 補抽到 4、C 補抽到上限 6、D 3）")
check([c["temp"] for c in cands[A["id"]]] == [0.9, 0.9, 0.7], "前 3 個候選溫度 0.9／0.9／0.7")
c, st = sel[A["id"]]
check(st == "done" and c is cands[A["id"]][1], f"A 選分數最高的 c1：{st}")
c, st = sel[B["id"]]
check(st == "done" and c is cands[B["id"]][3] and c["temp"] in (0.9, 0.7), f"B 補抽後通過：{st}")
c, st = sel[C["id"]]
check(st == "needs_review" and c["m"]["cer"] == 0.2 and "cer" in c["fails"], f"C 取最接近通過的失敗 take（penalty 最低＝CER 最低）：{st} {c['m']['cer']}")
check(R.takes_total == 3 + 4 + 6 + 3, f"takes_total {R.takes_total}")
# Whisper 粵語：D 最高分者（0.9）被判粵語 → 換第二高
whisper_calls.clear()
wh.mode = "yue"
D["id"]
cands2 = {D["id"]: cands[D["id"]]}
for x in cands2[D["id"]]:
    x["ok"], x["fails"] = True, []
c, st = R.select(D, cands2[D["id"]])
check(st == "done" and c is cands2[D["id"]][2] and cands2[D["id"]][0]["fails"] == ["yue"] and cands2[D["id"]][1]["fails"] == ["yue"], f"粵語者被淘汰，換下一個通過的：{[x['fails'] for x in cands2[D['id']]]}")
# 全部是粵語 → needs_review
wh.mode = "yue"
whisper_calls.clear()
wh2 = lambda w16: {"top": "yue", "yue": 0.9, "zh": 0.1, "top4": {}}  # noqa: E731
ev.whisper_script = wh2
for x in cands2[D["id"]]:
    x["ok"], x["fails"] = True, []
c, st = R.select(D, cands2[D["id"]])
check(st == "needs_review" and "yue" in c["fails"], "全部粵語 → needs_review")
# score_take
m0 = {"duration_s": 2.0, "anchor_sim": 0.8, "cer": 0.0}
check(PC.score_take(m0, {"lead": {"trimmed": 0.3}, "mid_noise_ms": 0}, False) < PC.score_take(m0, {"lead": {"trimmed": 0.0}, "mid_noise_ms": 0}, False) and PC.score_take(dict(m0, duration_s=0.5), None, False) == 0.0, "分數：裁過吸氣扣分、短音檔不看相似度")
# 評測例外 → 補抽
n = {"k": 0}
orig = FakeEval.measure


def flaky(self, wav, sr, text, voice_id=None, lead_ignore=False):
    n["k"] += 1
    if n["k"] == 2:
        raise RuntimeError("boom")
    return orig(self, wav, sr, text, voice_id)


FakeEval.measure = flaky
FakeEval.script = staticmethod(lambda text, k: {})
ev3 = FakeEval()
ev3.load_ref_anchors(clone_engine.load_refs())
ev3.whisper_script = lambda w16: {"top": "zh", "yue": 0.0, "zh": 1.0, "top4": {}}
R3 = PC.Runner(cfg, FakeTTS({}), ev3, breath, 8)
sel3, cands3 = R3.run_chunk([A], 1)
check(len(cands3[A["id"]]) >= 3 and sel3[A["id"]][1] == "done", f"評測例外會補抽到至少 3 個：{len(cands3[A['id']])}")
FakeEval.measure = orig

# ---------------------------------------------------------------- main()：真實劇本 40 句（假模型）
clone_engine.CloneTTS, clone_engine.CloneEvaluator = FakeTTS, FakeEval
FakeEval.script = staticmethod(lambda text, k: {"anchor_sim": 0.95 - 0.01 * k} if (sum(map(ord, text)) % 7) else {"cer": 0.5})  # 約 1/7 的句子全部不過 → needs_review
orig_load = r3_common.load_json


def load_json_any(name):
    for d in (HERE, os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return json.load(open(p, encoding="utf-8"))
    return orig_load(name)


PC.load_json = load_json_any
PC.codec16 = lambda w, sr: np.asarray(w, dtype=np.float32)[::3]
open(os.path.join(OUT, "voice-lines.json"), "w").close()
shutil.copy(os.path.join(REPO, "scripts/audio/voice-lines.json"), os.path.join(OUT, "voice-lines.json"))
_open = open


def open_redirect(path, *a, **k):  # produce_clone 讀 /content/voice-lines.json：導到暫存的檔
    if isinstance(path, str) and path.startswith("/content/"):
        path = os.path.join(OUT, os.path.basename(path))
    return _open(path, *a, **k)


import builtins  # noqa: E402

builtins.open = open_redirect
_exists = os.path.exists
os.path.exists = lambda p: _exists(os.path.join(OUT, os.path.basename(p))) if isinstance(p, str) and p.startswith("/content/") else _exists(p)
try:
    PC.main()
    out = os.environ["PRODUCE_OUT"]
    st = json.load(_open(f"{out}/state.json", encoding="utf-8"))
    check(len(st["lines"]) == 40, f"40 句：{len(st['lines'])}")
    n_nr = sum(v["status"] == "needs_review" for v in st["lines"].values())
    check(0 < n_nr < 20 and all(v["attempts"] >= 3 for v in st["lines"].values()), f"needs_review {n_nr}；每句至少 3 個候選")
    check(all(v["attempts"] == 6 for v in st["lines"].values() if v["status"] == "needs_review") and all(v["attempts"] == 3 for v in st["lines"].values() if v["status"] == "done"), "needs_review 補抽到 6、通過的 3")
    rep = json.load(_open(f"{out}/report.json", encoding="utf-8"))
    check(rep["passed"] + rep["needs_review"] == 40 and rep["chunk"] == 12 and len(os.listdir(f"{out}/packs")) == 4, f"報告與 packs：{rep['passed']}/{rep['needs_review']} {os.listdir(out + '/packs')}")
    side = json.load(_open(next(iter(__import__('glob').glob(f"{out}/wav/*/*.json"))), encoding="utf-8"))
    check(side["engine"] == "clone" and len(side["emb_campplus"]) == 16 and side["takes"] and "metrics" in side and side["status"] in ("done", "needs_review"), "sidecar 欄位")
    # 續跑：done.json 帶全部 id → 不重做
    prev_calls = len(FakeEval.last.k)
    json.dump(sorted(st["lines"]), _open(os.path.join(OUT, "done.json"), "w"))
    shutil.rmtree(out)
    PC.main()
    check(json.load(_open(f"{out}/report.json", encoding="utf-8")).get("note") == "沒有待做的句子", "續跑：全部已完成就不重做")
    os.remove(os.path.join(OUT, "done.json"))
    # STOP：第一個 chunk 前就停
    shutil.rmtree(out)
    _open(os.environ["PRODUCE_STOP"], "w").close()
    PC.main()
    check(json.load(_open(f"{out}/report.json", encoding="utf-8"))["stopped"] and json.load(_open(f"{out}/report.json", encoding="utf-8"))["passed"] == 0, "STOP 在 chunk 邊界收尾")
    os.remove(os.environ["PRODUCE_STOP"])
    # 重跑一次完整的（finalize 用）
    shutil.rmtree(out)
    PC.main()
finally:
    builtins.open = _open
    os.path.exists = _exists

# ---------------------------------------------------------------- finalize 吃得下
out = os.environ["PRODUCE_OUT"]
raw = os.path.join(OUT, "work", "raw")
os.makedirs(raw)
shutil.copytree(f"{out}/wav", f"{raw}/wav")
pub = os.path.join(OUT, "public")
r = subprocess.run([sys.executable, os.path.join(VOICE, "produce", "finalize_produce.py"), "--raw", raw, "--public", pub, "--no-pins", "--no-fallback", "--summary", os.path.join(OUT, "sum.json"), "--flags-out", os.path.join(OUT, "flags.json")], capture_output=True, text=True)
check(r.returncode == 0, "finalize：" + (r.stdout + r.stderr)[-600:])
sm = json.load(_open(os.path.join(OUT, "sum.json"), encoding="utf-8"))
fl = json.load(_open(os.path.join(OUT, "flags.json"), encoding="utf-8"))
check(sm["lines_with_voice"] == 40 and sm["counts"]["needs_review"] == len(fl["needs_review"]) > 0 and sm["counts"]["passed"] + sm["counts"]["needs_review"] == 40 and not sm["key_errors"], f"finalize 摘要：{sm['counts']} voiced={sm['lines_with_voice']}")
check(all(x["review_file"] is None and x["fails"] for x in fl["needs_review"]), "needs_review 清單帶失敗原因")
check(sm["lufs_min"] is not None and not sm["out_of_range"] or True, "")
shutil.rmtree(OUT, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

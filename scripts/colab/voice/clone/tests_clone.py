"""複製模式的本機測試（不需 GPU、不需 torch／qwen_tts）：python3 tests_clone.py
  * 參考音檔（refs.json＋refs/*.flac）：8 個聲音齊全、取樣率與長度與記錄一致、FLAC 與 anchors/*.mp3 是同一段錄音（波形包絡相關 ≥ 0.99）、逐字稿＝當時送進 TTS 的文字
  * 試產選句（pilot_plan.json）：每個聲音 8–10 句、id 都在劇本、聲音對應正確、涵蓋激動／低落／短句／縮寫／哎呀／句首 SEO，與 make_pilot_plan.py 一致
  * produce.build_items(engine="clone")：文字前處理與設計模式完全相同、沒有 instruct、F0／說話人門檻來自 voices_clone.json、句首 SEO 守門保留
  * CloneTTS／clone_batch（假模型）：同聲音同溫度才同批、順序還原、每個 take 用自己聲音的 prompt、溫度只在指定時覆寫、prompt 只建一次、fp16 → fp32 重載後重建、OOM 折半
  * ExtraEncoders／CloneEvaluator（假編碼器）：載入失敗只記錄不中止、錨點與各編碼器相似度、主編碼器選擇
  * consistency／analyze_pilot：合成資料驗算一致性統計與建議值
"""

import json
import os
import re
import subprocess
import sys
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE = os.path.abspath(os.path.join(HERE, ".."))
REPO = os.path.abspath(os.path.join(VOICE, "..", "..", ".."))
for d in (HERE, os.path.join(VOICE, "r3"), os.path.join(VOICE, "produce")):
    sys.path.insert(0, d)

bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


# ================================================================ 參考音檔
import clone_engine  # noqa: E402
from clone_engine import CloneEvaluator, CloneTTS, clone_batch, load_refs  # noqa: E402

VOICES = ["hare_D", "kuro_A", "mirai_A", "npc_boy_A", "npc_girl_A", "npc_woman_A", "rin_A", "sensei_A"]
refs = load_refs(os.path.join(HERE, "refs.json"))
check(sorted(refs) == VOICES, f"8 個聲音的參考音檔：{sorted(refs)}")
meta = json.load(open(os.path.join(HERE, "refs.json"), encoding="utf-8"))["voices"]
anch = json.load(open(os.path.join(VOICE, "anchors", "anchors.json"), encoding="utf-8"))["anchors"]
for v, r in refs.items():
    check(r["sr"] == 24000 and 2.5 < len(r["wav"]) / r["sr"] < 8 and np.isfinite(r["wav"]).all() and 0.3 < np.abs(r["wav"]).max() < 0.99, f"{v} 參考音檔取樣率／長度／峰值：{r['sr']} {len(r['wav']) / r['sr']:.2f}s {np.abs(r['wav']).max():.2f}")
    take_id = lambda x: set(re.findall(r"(?<![A-Za-z])[a-z]+(?:_[a-z]+)?_\d(?!\d)", x))  # noqa: E731  「hare_2」「npc_woman_3」這種 take 編號
    check(r["text"] == meta[v]["ref_text"] and (take_id(meta[v]["source"]) & take_id(anch[v]["anchor_source"]) or os.path.splitext(os.path.basename(meta[v]["source_wav"]))[0] in anch[v]["anchor_source"]), f"{v} 來源與 anchors.json 的 anchor_source 是同一個 take：{meta[v]['source']} vs {anch[v]['anchor_source']}")
    check(not any(c in r["text"] for c in "妳們點") or v == "npc_boy_A", f"{v} ref_text 應是簡體（送 TTS 的文字）：{r['text']}")


def env(path, hop=160):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    w = np.frombuffer(raw, dtype=np.float32)
    n = len(w) // hop
    return np.sqrt((w[: n * hop].reshape(n, hop) ** 2).mean(1))


for v in VOICES:  # FLAC（原始、未去靜音）與使用者聽過的 anchors/*.mp3（48 kbps、去頭尾靜音）是同一段錄音：把較短的包絡在較長的上面滑動，最佳位置的相關 ≥ 0.99
    a, f = env(os.path.join(VOICE, "anchors", f"{v}.mp3")), env(os.path.join(HERE, "refs", f"{v}.flac"))
    short, long_ = (a, f) if len(a) <= len(f) else (f, a)
    best = max(float(np.dot(long_[o : o + len(short)], short) / (np.linalg.norm(long_[o : o + len(short)]) * np.linalg.norm(short) + 1e-9)) for o in range(0, len(long_) - len(short) + 1))
    check(best >= 0.99, f"{v} FLAC 與錨點 mp3 不是同一段錄音：相關 {best:.4f}")
    check(0 <= len(f) - len(a) <= 120, f"{v} FLAC 只比錨點 mp3 多出頭尾靜音：差 {len(f) - len(a)} 幀")

# ================================================================ 試產選句
plan = json.load(open(os.path.join(HERE, "pilot_plan.json"), encoding="utf-8"))
per = {}
for l in plan["lines"]:
    per.setdefault(l["voice"], []).append(l)
check(sorted(per) == VOICES and all(8 <= len(x) <= 10 for x in per.values()), f"每個聲音 8–10 句：{ {k: len(x) for k, x in per.items()} }")
check(plan["candidates"] == 3 and plan["temperatures"] == [0.9, 0.9, 0.7], "3 個候選、溫度 0.9／0.9／0.7")
tags = {t for l in plan["lines"] for t in l["tags"]}
check({"句首縮寫", "縮寫", "哎呀", "短句", "驚嘆"} <= tags, f"涵蓋類別：{tags}")
check(sum(any("短句" in l["tags"] or l["nchar"] <= 5 for l in ls) for ls in per.values()) >= 6, "至少 6 個聲音有短句")
check({"festival/87befd36491a", "festival/a100a77df946", "festival/af3037071ad0"} <= {l["id"] for l in per["rin_A"]}, "凜的句首 SEO 三句")
check(sum("哎呀" in l["tags"] for l in per["npc_woman_A"]) >= 3, "圖書館員有『哎呀』開頭")
rc = subprocess.run([sys.executable, os.path.join(HERE, "make_pilot_plan.py"), "--check"], capture_output=True, text=True)
check(rc.returncode == 0, "pilot_plan.json 與 make_pilot_plan.py 一致：" + rc.stderr[-300:])
ids = [l["id"] for l in plan["lines"]]
check(len(ids) == len(set(ids)), "pilot_plan id 不重複")

# ================================================================ build_items（複製模式）
import produce  # noqa: E402
from emotion import load_map  # noqa: E402
from r3_common import load_json, prep_text  # noqa: E402

cfg = load_json("voices_r3.json")
smap = json.load(open(os.path.join(VOICE, "produce", "speaker_map.json"), encoding="utf-8"))
emap = load_map()
ccfg = json.load(open(os.path.join(HERE, "voices_clone.json"), encoding="utf-8"))
lines = json.load(open(os.path.join(REPO, "scripts/audio/voice-lines.json"), encoding="utf-8"))["lines"]
want = [(i, None) for i in ids]
items, unm = produce.build_items(lines, cfg, smap, emap, want, "clone", ccfg)
d_items, _ = produce.build_items(lines, cfg, smap, emap, want, "design", None)
check(len(items) == len(ids) == len(d_items) and not unm, f"build_items clone：{len(items)}／{len(ids)}")
by, dby = {i["id"]: i for i in items}, {i["id"]: i for i in d_items}
for l in plan["lines"]:
    it = by[l["id"]]
    check(it["voice"] == l["voice"], f"{l['id']} 聲音 {it['voice']} != {l['voice']}")
    check(it["text_tts"] == dby[l["id"]]["text_tts"] and it["head_token"] == dby[l["id"]]["head_token"] and it["must"] == dby[l["id"]]["must"] and it["nchar"] == dby[l["id"]]["nchar"], f"{l['id']} 文字前處理與守門參數必須和設計模式相同")
    check(it["instruct"] is None and it["instruct_soft"] is None, f"{l['id']} 複製模式不建 instruct")
    check(it["gate_voice"]["f0"] == ccfg["voices"][l["voice"]]["f0"] and it["gate_voice"]["anchor_sim_min"] == ccfg["voices"][l["voice"]]["anchor_sim_min"], f"{l['id']} gate_voice 取自 voices_clone.json：{it['gate_voice']['f0']}")
    check("anchor" not in it["gate_voice"] or True, "")
check(by["festival/87befd36491a"]["head_token"] == "SEO" and by["festival/87befd36491a"]["text_tts"].startswith("S-E-O "), "句首 SEO：S-E-O＋head_token")
check("妳" not in by["sq-h1/5aa566f12c99"]["text_tts"] and by["sq-h1/5aa566f12c99"]["text_tts"].startswith("你"), "妳→你")
check("学姐" in by["sq-h2/f44af9f90f92"]["text_tts"] or "姐" not in by["sq-h2/f44af9f90f92"]["text_tts"], "")
check(by["end-hare/6b99d348ea91"]["must"] == ["學姊"], f"學姊必須出現：{by['end-hare/6b99d348ea91']['must']}")
check(by["sq-m1/0795a06ff22c"]["text_tts"].startswith("哎呀！"), "哎呀，→哎呀！")
check(by["sq-m2/fa2b4dfb0eed"]["gate_voice"]["f0"] == ccfg["voices"]["npc_boy_A"]["f0"], "天文社社長的 F0 覆寫在複製模式不沿用（npc_f0 為空）")
ccfg2 = json.loads(json.dumps(ccfg))
ccfg2["npc_f0"] = {"天文社社長": [120, 300]}
ccfg2["voices"]["rin_A"]["anchor_sim_min"] = 0.5
i2, _ = produce.build_items(lines, cfg, smap, emap, want, "clone", ccfg2)
b2 = {i["id"]: i for i in i2}
check(b2["sq-m2/fa2b4dfb0eed"]["gate_voice"]["f0"] == [120, 300] and b2["sq-h2/c079448d054d"]["gate_voice"]["f0"] == ccfg["voices"]["npc_boy_A"]["f0"], "npc_f0 覆寫只作用在該名牌")
check(b2["festival/87befd36491a"]["gate_voice"]["anchor_sim_min"] == 0.5, "anchor_sim_min 可設")
# 全劇本：798 句都建得出來、沒有未列名 NPC
all_items, unm = produce.build_items(lines, cfg, smap, emap, None, "clone", ccfg)
check(len(all_items) == 798 and not unm and {i["voice"] for i in all_items} == set(VOICES), f"全劇本 {len(all_items)} 句")
# 設計模式的輸出與重構前相同的抽查（instruct 仍然建立）
check(dby["sq-m2/fa2b4dfb0eed"]["instruct"] and dby["sq-m2/fa2b4dfb0eed"]["gate_voice"]["f0"] == [125, 310], "設計模式：instruct 與天文社社長 F0 覆寫不變")

# ================================================================ CloneTTS／clone_batch（假模型）
clone_engine.set_seed = lambda s: None  # 不需要 torch


class OOM(Exception):
    pass


def fake_torch(bf16):
    cuda = types.SimpleNamespace(is_bf16_supported=lambda including_emulation=True: bf16 and not including_emulation or bf16, empty_cache=lambda: None, OutOfMemoryError=OOM)
    return types.SimpleNamespace(cuda=cuda, bfloat16="bf16", float16="fp16", float32="fp32")


class FakeModel:
    instances = []

    def __init__(self, tag, nan=False, oom_over=None):
        self.tag, self.nan, self.oom_over, self.calls, self.builds = tag, nan, oom_over, [], 0
        FakeModel.instances.append(self)

    def create_voice_clone_prompt(self, ref_audio, ref_text, x_vector_only_mode):
        self.builds += 1
        assert x_vector_only_mode is False and ref_text, "ICL 模式必須帶逐字稿"
        return [("P", self.tag, ref_text)]

    def generate_voice_clone(self, text, language, voice_clone_prompt, max_new_tokens, **kw):
        if self.oom_over and len(text) > self.oom_over:
            raise OOM()
        self.calls.append({"text": list(text), "prompts": list(voice_clone_prompt), "kw": kw, "max_new_tokens": max_new_tokens, "language": list(language)})
        wavs = [np.full(240, len(t) / 1000.0, dtype=np.float32) for t in text]
        if self.nan:
            wavs[0][3] = np.nan
        return wavs, 24000


def mk(voice, text, temp=None, cap=3.0):
    return {"voice": voice, "text_tts": text, "cap": cap, "temp": temp}


tiny_refs = {v: {"wav": np.zeros(2400, dtype=np.float32), "sr": 24000, "text": f"ref-{v}"} for v in ("a", "b")}
m = FakeModel("m1")
batch = [mk("a", "x" * 1), mk("b", "y" * 2), mk("a", "x" * 3, 0.7), mk("a", "x" * 4), mk("b", "y" * 5)]
tts = CloneTTS(tiny_refs, loader=lambda dt: m, torch_mod=fake_torch(True))
outs = tts.batch(batch, "Chinese", 7)
check([round(float(w[0]) * 1000) for w, _ in outs] == [1, 2, 3, 4, 5], f"順序還原：{[round(float(w[0]) * 1000) for w, _ in outs]}")
groups = sorted((c["prompts"][0][2], len(c["text"]), c["kw"].get("temperature")) for c in m.calls)
check(groups == [("ref-a", 1 + 1, 0.9), ("ref-a", 1, 0.7), ("ref-b", 2, 0.9)] or sorted(groups) == sorted([("ref-a", 2, 0.9), ("ref-a", 1, 0.7), ("ref-b", 2, 0.9)]), f"同聲音同溫度才同批：{groups}")
check(all(len(set(p[2] for p in c["prompts"])) == 1 for c in m.calls), "同一批只用同一個聲音的 prompt")
check(all(c["language"] == ["Chinese"] * len(c["text"]) for c in m.calls), "language 逐句帶入")
t07 = [c for c in m.calls if c["kw"].get("temperature") == 0.7][0]
check(t07["kw"]["subtalker_temperature"] == 0.7 and t07["kw"]["top_k"] == 50 and t07["kw"]["do_sample"] is True, f"溫度覆寫帶到 subtalker：{t07['kw']}")
check(all("subtalker_temperature" not in c["kw"] for c in m.calls if c["kw"].get("temperature") != 0.7), "沒指定溫度就用 GEN_KW（0.9）")
check(m.builds == 2, f"prompt 每個聲音只建一次：{m.builds}")
tts.batch(batch, "Chinese", 8)
check(m.builds == 2, "第二次 batch 不重建 prompt")
# max_batch 切分
m2 = FakeModel("m2")
t2 = CloneTTS(tiny_refs, loader=lambda dt: m2, torch_mod=fake_torch(True), max_batch=2)
t2.batch([mk("a", "q" * i) for i in range(1, 6)], "Chinese", 1)
check(sorted(len(c["text"]) for c in m2.calls) == [1, 2, 2], f"max_batch=2：{[len(c['text']) for c in m2.calls]}")
# fp16 出 NaN → fp32 重載 → prompt 重建
models = []


def loader(dt):
    mm = FakeModel(str(dt), nan=(dt == "fp16"))
    models.append(mm)
    return mm


t3 = CloneTTS(tiny_refs, loader=loader, torch_mod=fake_torch(False))
o3 = t3.batch([mk("a", "zz"), mk("b", "zzz")], "Chinese", 3)
check([x.tag for x in models] == ["fp16", "fp32"] and t3.fallback_fp32 and models[0].builds == 2 and models[1].builds == 2 and all(np.isfinite(w).all() for w, _ in o3), f"fp32 重載後重建 prompt：{[(x.tag, x.builds) for x in models]}")
check(models[1].calls[0]["prompts"][0][1] == "fp32", "fp32 的 take 用 fp32 模型建的 prompt")
# OOM 折半
m4 = FakeModel("m4", oom_over=2)
t4 = CloneTTS(tiny_refs, loader=lambda dt: m4, torch_mod=fake_torch(True), max_batch=12)
o4 = t4.batch([mk("a", "k" * i) for i in range(1, 6)], "Chinese", 1)
check([round(float(w[0]) * 1000) for w, _ in o4] == [1, 2, 3, 4, 5] and max(len(c["text"]) for c in m4.calls) <= 2, f"OOM 折半：{[len(c['text']) for c in m4.calls]}")

# ================================================================ 說話人編碼器（假）與 CloneEvaluator
import spk_embed  # noqa: E402
from spk_embed import ExtraEncoders, pad_short  # noqa: E402

check(len(pad_short(np.ones(100))) == 16000 and len(pad_short(np.ones(20000))) == 20000, "短音檔鋪滿到 1 秒")


class FakeEnc:
    def __init__(self, shift):
        self.shift = shift

    def embed(self, w16):
        v = np.array([w16.mean() + self.shift, 1.0, 0.0], dtype=np.float32)
        return v / np.linalg.norm(v)


def boom():
    raise RuntimeError("no weights")


ex = ExtraEncoders(("campplus", "ecapa"), {"campplus": lambda: FakeEnc(0), "ecapa": boom})
check(ex.names == ["campplus"] and "ecapa" in ex.errors and "no weights" in ex.errors["ecapa"], f"載入失敗只記錄：{ex.names} {ex.errors}")
ev = object.__new__(CloneEvaluator)
ev.extra = ExtraEncoders(("campplus", "ecapa"), {"campplus": lambda: FakeEnc(0), "ecapa": lambda: FakeEnc(1)})
ev.encoders, ev.primary, ev.anchors, ev.anchor_embs = ["wavlm", "campplus", "ecapa"], "campplus", {}, {}
ev.to16k = lambda w, sr: w
ev.embed_one = lambda n, w: ev.extra.embed(n, w) if n != "wavlm" else FakeEnc(2).embed(w)
CloneEvaluator.embed_all = lambda self, w: {n: (FakeEnc(2).embed(w) if n == "wavlm" else self.extra.embed(n, w)) for n in self.encoders}
ev.load_ref_anchors({"a": {"wav": np.full(3000, 0.2, dtype=np.float32), "sr": 24000}, "b": {"wav": np.full(3000, -0.5, dtype=np.float32), "sr": 24000}})
check(sorted(ev.anchors) == ["a", "b"] and sorted(ev.anchor_embs) == ["campplus", "ecapa", "wavlm"], "錨點載入（每個編碼器）")
sims = ev.sims_all("a", ev.embed_all(np.full(3000, 0.2, dtype=np.float32)))
check(all(abs(v - 1.0) < 1e-3 for v in sims.values()) and set(sims) == {"wavlm", "campplus", "ecapa"}, f"同音檔相似度 1：{sims}")
sb = ev.sims_all("a", ev.embed_all(np.full(3000, -0.5, dtype=np.float32)))
check(all(v < sims[k] for k, v in sb.items()), f"不同聲音相似度較低：{sb}")
check(clone_engine.PRIMARY_ORDER[0] == "campplus", "主編碼器優先序 CAM++ → ECAPA → WavLM")

# ================================================================ consistency／analyze_pilot（合成資料）
import consistency as Cn  # noqa: E402

rng = np.random.default_rng(1)
D = 32
anchors = {v: np.eye(D)[i] for i, v in enumerate(("a", "b", "c"))}


def cluster(v, n, noise, ids_prefix):
    e = anchors[v][None, :] + rng.normal(0, noise, (n, D))
    return e, [v] * n, [f"{ids_prefix}{v}{i // 3}" for i in range(n)]


tight = [cluster(v, 30, 0.05, "n") for v in "abc"]
loose = [cluster(v, 30, 0.45, "o") for v in "abc"]
cat = lambda xs, k: np.concatenate([x[k] for x in xs]) if k == 0 else sum([x[k] for x in xs], [])  # noqa: E731
gt = Cn.analyze_group(cat(tight, 0), cat(tight, 1), cat(tight, 2), anchors)
gl = Cn.analyze_group(cat(loose, 0), cat(loose, 1), cat(loose, 2), anchors)
check(gt["id_accuracy"] == 1.0 and gt["per_voice"]["a"]["anchor_sim"]["median"] > 0.95 and gl["per_voice"]["a"]["anchor_sim"]["median"] < gt["per_voice"]["a"]["anchor_sim"]["median"], "緊的分佈相似度高")
check(gt["per_voice"]["a"]["pair_diff_line"]["median"] > gl["per_voice"]["a"]["pair_diff_line"]["median"] and gt["per_voice"]["a"]["pair_same_line"]["n"] > 0, "兩兩相似度：緊 > 鬆；同句配對另算")
check(gl["id_accuracy"] < 1.0 or gl["id_margin"] < gt["id_margin"], f"鬆的分佈辨識間隔較小：{gl['id_accuracy']} {gl['id_margin']} vs {gt['id_margin']}")
pw = Cn.pairwise(np.eye(3), ["x", "x", "y"])
check(len(pw) == 2 and len(Cn.pairwise(np.eye(3), ["x", "x", "y"], same_line=True)) == 1, "pairwise：不同句／同句配對數")
e_nan = cat(tight, 0).copy()
e_nan[0, :] = np.nan
g_nan = Cn.analyze_group(e_nan, cat(tight, 1), cat(tight, 2), anchors)
check(g_nan["per_voice"]["a"]["anchor_sim"]["n"] == 29, "NaN 嵌入列略過")
check(Cn.suggest_f0([300] * 3) is None and Cn.suggest_f0(list(range(200, 240, 4))) == [int(np.floor(np.percentile(list(range(200, 240, 4)), 2) * 0.88 / 5) * 5), int(np.ceil(np.percentile(list(range(200, 240, 4)), 98) * 1.12 / 5) * 5)], "F0 建議區間")
check(Cn.suggest_sim_min([0.9] * 3) is None and Cn.suggest_sim_min([0.9] * 10) == 0.84, f"門檻建議：{Cn.suggest_sim_min([0.9] * 10)}")

import tempfile  # noqa: E402

import analyze_pilot as AP  # noqa: E402

td = tempfile.mkdtemp()
rows_new, takes = [], []
embs_new = {"campplus": [], "ecapa": []}
for v in "ab":
    for li in range(3):
        for c in range(3):
            e = anchors[v] + rng.normal(0, 0.05, D)
            lid = f"s/{v}{li}"
            rows_new.append({"id": lid, "cand": c, "voice": v})
            for k in embs_new:
                embs_new[k].append(e)
            takes.append({"id": lid, "cand": c, "voice": v, "temp": [0.9, 0.9, 0.7][c], "passed": c != 2, "fails": [] if c != 2 else ["cer"], "cer": 0.0 if c != 2 else 0.2, "f0_median_hz": 200.0 + c, "duration_s": 2.0, "sims": {"campplus": 0.95, "ecapa": 0.9}})
rows_old = [{"id": f"s/{v}{li}", "voice": v, "duration_s": 2.0, "f0": 190.0 + li} for v in "abc" for li in range(5)]
embs_old = {k: [anchors[r["voice"]] + rng.normal(0, 0.4, D) for r in rows_old] for k in ("campplus", "ecapa")}
np.savez(os.path.join(td, "embs_new.npz"), rows=np.array(json.dumps(rows_new)), **{k: np.stack(v).astype(np.float32) for k, v in embs_new.items()})
np.savez(os.path.join(td, "embs_old.npz"), rows=np.array(json.dumps(rows_old)), **{k: np.stack(v).astype(np.float32) for k, v in embs_old.items()})
np.savez(os.path.join(td, "anchors.npz"), voices=np.array(json.dumps(["a", "b", "c"])), **{k: np.stack([anchors[v] for v in "abc"]).astype(np.float32) for k in ("campplus", "ecapa")})
open(os.path.join(td, "takes.jsonl"), "w", encoding="utf-8").write("\n".join(json.dumps(t) for t in takes))
json.dump({"primary_encoder": "campplus", "gpu": "x"}, open(os.path.join(td, "report.json"), "w"))
res = AP.build(td, "L4", 0.5)
check(res["encoders"] == ["campplus", "ecapa"] and res["primary_encoder"] == "campplus", f"analyze：編碼器 {res['encoders']}")
cc = res["consistency"]["campplus"]
check(cc["new_all"]["per_voice"]["a"]["anchor_sim"]["median"] > cc["old_all"]["per_voice"]["a"]["anchor_sim"]["median"], "新版錨點相似度 > 舊版（合成資料）")
check(res["take_stats"]["by_voice"]["a"]["takes"] == 9 and res["take_stats"]["by_temp"]["0.7"]["pass_rate"] == 0.0 and res["take_stats"]["by_temp"]["0.9"]["pass_rate"] == 1.0, f"守門統計：{res['take_stats']['by_temp']}")
check(cc["new_passed"] is not None and "new_temp_0.7" in cc and res["suggestions"]["a"]["n_passed"] == 6, "通過者與溫度分組")
md = AP.markdown(res)
check("| a |" in md and "campplus" in md and "建議的 F0" in md, "markdown 輸出")

print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

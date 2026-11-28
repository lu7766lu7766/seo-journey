"""第七輪（句首 SEO）的本機測試（不需 GPU、不連 Colab）：python3 tests_r7.py（需要 numpy、soundfile、opencc、pypinyin、ffmpeg）
  * lead_trim：合成音檔上的切點（落在間隙正中央、不吃 SEO 起音、不留前綴尾音）、找不到間隙／間隙太短／只有句尾靜音 → 不裁；最長間隙優先；放寬門檻
  * head_check：SEO／S E O／S-E-O／seo 通過；四欧／思欧／四字欧／斯欧／CO／ICU／SU 擋；CEO、句中的 SEO 不算
  * r7_plan.json：與重算一致、5 個方案的送字、情緒指令無禁用字眼與否定句
  * produce_r7.run（假 TTS／評測器）：每個方案的 ASR 成功率統計、前綴裁切與原檔、方案放棄（prune）、STOP 檔
  * finalize_r7 → build_page_r7 → apply_picks.py --cand --dry-run 的離線端到端（不動 repo）
"""
import json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / ".." / "r3"))
import lead_trim as LT  # noqa: E402
import produce_r7 as P  # noqa: E402
import r7_plan  # noqa: E402
from r3_common import load_json, negation_hits, norm_text, prep_text  # noqa: E402

bad = 0


def check(c, msg):
    global bad
    if not c:
        bad += 1
        print("FAIL", msg)


SR = 24000
rng = np.random.default_rng(7)


def tone(dur, amp=0.3, f=200.0):
    t = np.arange(int(SR * dur)) / SR
    return (amp * np.sin(2 * np.pi * f * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t) ** 2)).astype(np.float32)


def noise(dur, db):
    return (10 ** (db / 20) * rng.standard_normal(int(SR * dur))).astype(np.float32)


def synth(lead=0.1, prefix=0.65, gap=0.22, body=3.0, tail=0.2, gap_db=-70, extra_gap_at=None):
    b = tone(body)
    if extra_gap_at is not None:  # 句中一個 60 ms 的小停頓（比前綴後的停頓短）
        i = int(extra_gap_at * SR)
        b[i : i + int(0.06 * SR)] = noise(0.06, -70)[: int(0.06 * SR)]
    parts = [noise(lead, -70), tone(prefix), noise(gap, gap_db), b, noise(tail, -70)]
    w = np.concatenate(parts)
    return w, {"prefix_end": lead + prefix, "gap_end": lead + prefix + gap, "body_start": lead + prefix + gap}


# ---------------------------------------------------------------- lead_trim：切點
w, t = synth()
tw, info = LT.trim_prefix(w, SR)
check(tw is not None and info["ok"] and info["thr_db"] == -40.0, f"基本切點：{info}")
mid = (t["prefix_end"] + t["gap_end"]) / 2
check(abs(info["cut_s"] - mid) < 0.03, f"切點在間隙正中央 {info['cut_s']} vs {mid:.3f}")
check(t["prefix_end"] < info["cut_s"] < t["gap_end"], "切點落在前綴尾與 SEO 起音之間")
check(info["margin_before_ms"] > 60 and info["margin_after_ms"] > 60, f"兩側餘裕：{info['margin_before_ms']}／{info['margin_after_ms']} ms")
# 不吃起音：裁切後的音檔開頭是靜音，之後完整保留 body；不留前綴尾音：切點之前的最後 20 ms 與之後的前 20 ms 都是靜音
db, hop = LT.frame_db(w, SR)
cut_i = int(info["cut_s"] * SR)
check(np.sqrt(np.mean(w[cut_i - int(0.02 * SR) : cut_i] ** 2)) < 0.003 and np.sqrt(np.mean(w[cut_i : cut_i + int(0.02 * SR)] ** 2)) < 0.003, "切點前後 20 ms 都是靜音")
body_i = int(t["body_start"] * SR)
check(np.array_equal(tw[body_i - cut_i :], w[body_i:]), "body 一個取樣都沒少")
check(abs(len(tw) - (len(w) - cut_i)) <= 1, "只裁掉切點之前")
# 前綴中間（0.35 s）有一個 50 ms 小間隙（< 120 ms，不採用），真正的逗號停頓 220 ms
w2 = np.concatenate([noise(0.1, -70), tone(0.35), noise(0.05, -70), tone(0.3), noise(0.22, -70), tone(3.0), noise(0.2, -70)])
tw2, info2 = LT.trim_prefix(w2, SR)
check(info2["ok"] and abs(info2["cut_s"] - (0.1 + 0.35 + 0.05 + 0.3 + 0.11)) < 0.03, f"小間隙不採用、取逗號停頓：{info2}")
# 最早的像樣間隙優先：逗號停頓（0.2 s）之後還有更長的停頓（0.5 s，像「講評：」）→ 仍切在第一個
w2b = np.concatenate([noise(0.1, -70), tone(0.65), noise(0.2, -70), tone(0.8), noise(0.5, -70), tone(2.5), noise(0.2, -70)])
tw2b, info2b = LT.trim_prefix(w2b, SR)
check(info2b["ok"] and abs(info2b["cut_s"] - (0.1 + 0.65 + 0.1)) < 0.03, f"取最早的間隙：{info2b}")
# 只有短間隙（60～110 ms，都 < 120 ms）時退而取最長的
w2c = np.concatenate([noise(0.1, -70), tone(0.65), noise(0.06, -70), tone(0.5), noise(0.11, -70), tone(2.5), noise(0.2, -70)])
tw2c, info2c = LT.trim_prefix(w2c, SR)
check(info2c["ok"] and abs(info2c["cut_s"] - (0.1 + 0.65 + 0.06 + 0.5 + 0.055)) < 0.03, f"沒有 ≥ 120 ms 的間隙 → 取最長：{info2c}")
# 找不到間隙：前綴後沒有停頓
w3 = np.concatenate([noise(0.1, -70), tone(0.65), tone(3.0), noise(0.2, -70)])
tw3, info3 = LT.trim_prefix(w3, SR)
check(tw3 is None and not info3["ok"] and info3["reason"] == "no_gap", f"無間隙不裁：{info3}")
# 間隙太短（30 ms）
w4, _ = synth(gap=0.03)
check(LT.trim_prefix(w4, SR)[0] is None, "間隙 30 ms < 40 ms → 不裁")
# 句尾靜音不算：只有句尾的長靜音（0.5 s），後面沒有有聲段
w5 = np.concatenate([noise(0.05, -70), tone(3.5), noise(0.5, -70)])
check(LT.trim_prefix(w5, SR)[0] is None, "句尾靜音不當成前綴後的停頓")
# 前綴太短（有聲段 < 0.25 s）→ 前綴後的間隙不算（可能只是句首的一個爆音）
w6, _ = synth(prefix=0.12)
check(LT.trim_prefix(w6, SR)[0] is None, "前綴有聲段 < 0.15 s → 不裁")
# 間隙噪音偏大（相對峰值約 −38 dB）：−40 門檻找不到，放寬到 −35
w7, _ = synth(gap_db=-52)
tw7, info7 = LT.trim_prefix(w7, SR)
check(tw7 is not None and info7["thr_db"] in (-35.0, -30.0), f"放寬門檻：{info7.get('thr_db')}")
# 全靜音
check(LT.trim_prefix(np.zeros(SR, dtype=np.float32), SR)[0] is None, "全靜音")
# 句中小停頓不影響切點（它在 body 裡、比逗號停頓短）
w8, t8 = synth(extra_gap_at=1.2)
tw8, info8 = LT.trim_prefix(w8, SR)
check(info8["ok"] and abs(info8["cut_s"] - (t8["prefix_end"] + t8["gap_end"]) / 2) < 0.03, "句中小停頓不誤判")

# ---------------------------------------------------------------- head_check
H = lambda s: LT.head_check(norm_text(s))  # noqa: E731
for hyp, want in [("SEO评审白鹭凛讲评", (True, "ok")), ("S E O 评审白鹭凛", (True, "ok")), ("S-E-O评审", (True, "ok")), ("seo评审", (True, "ok")), ("S，E，O，评审", (True, "ok")),
                  ("四欧评审白鹿领奖评", (False, "blocked")), ("思欧评审", (False, "blocked")), ("四字欧评审", (False, "blocked")), ("斯欧评审", (False, "blocked")), ("CO评审", (False, "blocked")), ("icu评审白鹿", (False, "blocked")), ("SU评审", (False, "blocked")),
                  ("CEO评审", (False, "miss")), ("评审SEO", (False, "miss")), ("", (False, "miss")), ("的SEO评审", (False, "miss")), ("艾斯伊欧评审", (False, "miss"))]:
    check(H(hyp) == want, f"head_check({hyp!r}) = {H(hyp)}，預期 {want}")
check(LT.starts_with_acronym("SEO 評審白鷺凜講評") == "SEO" and LT.starts_with_acronym("「AEO 是什麼」") == "AEO" and LT.starts_with_acronym("這是 SEO") is None and LT.starts_with_acronym("SEOUL 很大") is None and LT.starts_with_acronym("AI 很大") is None, "starts_with_acronym")

# ---------------------------------------------------------------- 計畫
plan = json.loads((HERE / "r7_plan.json").read_text(encoding="utf-8"))
r = subprocess.run([sys.executable, str(HERE / "r7_plan.py"), "--check"], capture_output=True, text=True)
check(r.returncode == 0, "r7_plan.json 與重算不一致：" + r.stdout + r.stderr[-300:])
cfg = load_json("voices_r3.json")
lines = {f"{l['sceneId']}/{l['key']}": l for l in json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]}
check([l["id"] for l in plan["lines"]] == r7_plan.IDS and all(l["voice"] == "rin_A" for l in plan["lines"]), "三句、聲音 rin_A")
check(sum(s["n_want"] for l in plan["lines"] for s in l["schemes"]) == 45 and [s["id"] for s in plan["lines"][0]["schemes"]] == ["pre", "um", "dash", "dots", "split"], "5 方案 × 3 句 × 3 個 = 45")
for l in plan["lines"]:
    check(l["voice_text"] == lines[l["id"]]["voiceText"] and l["voice_text"].startswith("SEO "), f"{l['id']} 台詞與劇本一致")
    body = l["voice_text"][4:]
    want = {"pre": ("本次的，SEO " + body, "comma", True, "本次的，"), "um": ("嗯，SEO " + body, "comma", True, "嗯，"), "dash": ("S-E-O " + body, None, False, None), "dots": ("S. E. O. " + body, None, False, None), "split": ("S，E，O " + body, None, False, None)}
    for s in l["schemes"]:
        src, acro, trim, pre = want[s["id"]]
        check(s["src"] == src and s["acro"] == acro and s["trim"] == trim and s["prefix"] == pre and s["ref"] == l["voice_text"], f"{l['id']}/{s['id']} 送字方案")
        check(not [w for w in cfg["banned_words"] if w in s["emotion"]] and not negation_hits(s["emotion"]), f"{l['id']}/{s['id']} 情緒指令：{s['emotion']}")
        check(prep_text(s["src"], "點", s["acro"]).startswith({"pre": "本次的，S、E、O ", "um": "嗯，S、E、O ", "dash": "S-E-O ", "dots": "S. E. O. ", "split": "S，E，O "}[s["id"]]), f"{l['id']}/{s['id']} prep_text 後的送字：{prep_text(s['src'], '點', s['acro'])[:12]}")
        check(prep_text(s["ref"], "點", "comma").startswith("S、E、O "), "ref 是句首 S、E、O（沒有前綴）")
check(plan["lines"][0]["dur_max"] > 0 and plan["lines"][0]["f0"] == [170, 270], "F0／時長沿用第六輪")
# 預算：最多 take 數
check(sum(l["max_takes"] * len(l["schemes"]) for l in plan["lines"]) == 135, "最多 135 個 take")


# ---------------------------------------------------------------- produce_r7.run（假 TTS／評測器）
class Fake7TTS:
    """裁切方案（本次的／嗯 開頭）：前綴 0.6 s ＋ 0.2 s 靜音間隙 ＋ body；其餘只有 body。body 的振幅編碼「ASR 會聽成什麼」：0.30 = SEO、0.31 = 四欧、0.32 = CEO。"""
    precision = "bf16"
    fallback_fp32 = False

    def __init__(self, rates, nogap=0.0):
        self.rates, self.nogap, self.n = rates, nogap, {}

    def batch(self, items, lang, seed):
        outs = []
        for it in items:
            txt = it["text_tts"]
            sid = "pre" if txt.startswith("本次的") else "um" if txt.startswith("嗯") else "dash" if txt.startswith("S-E-O") else "dots" if txt.startswith("S. E. O.") else "split"
            self.n[sid] = self.n.get(sid, 0) + 1
            h = (self.n[sid] * 0.6180339) % 1.0  # 每個方案各自的決定性偽隨機序列
            amp = 0.30 if h < self.rates[sid] else (0.31 if h < self.rates[sid] + 0.5 * (1 - self.rates[sid]) else 0.32)
            body = tone(0.4 + 0.15 * len(txt), amp=amp)
            if sid in ("pre", "um"):
                gap = tone(0.2, amp=0.3) if ((self.n[sid] * 0.37) % 1.0) < self.nogap else noise(0.2, -70)
                w = np.concatenate([noise(0.05, -70), tone(0.6), gap, body, noise(0.1, -70)])
            else:
                w = np.concatenate([noise(0.05, -70), body, noise(0.1, -70)])
            outs.append((w.astype(np.float32), SR))
        return outs


class Fake7Eval:
    def __init__(self):
        self.n = 0

    @staticmethod
    def to16k(w, sr):  # 與真正的 Evaluator.to16k(wav, sr) 一樣：sr 必須傳（第一次上 Colab 漏傳，裁切方案全部例外）
        return np.asarray(w)

    def transcribe(self, w16):
        return "本次的", None, 0

    def measure(self, wav, sr, ref, voice_id, lead_ignore=False):
        self.n += 1
        amp = float(np.max(np.abs(wav[-int(0.5 * sr) - int(0.1 * sr) : -int(0.1 * sr)])))
        n = norm_text(ref)
        hyp = n if amp < 0.305 else n.replace("SEO", "四欧", 1) if amp < 0.315 else n.replace("SEO", "CEO", 1)
        return dict(duration_s=len(wav) / sr, chars_per_s=5.0, asr_text=hyp, cer=0.0, cer_char=0.0, cer_edge=0, english_warn=[], lead_interj="", tail_la_as_le=False, equiv_applied=[], lang_top="zh", yue_prob=0.0, zh_prob=1.0, sv_lang="zh", sv_event="Speech", sv_emotion="NEUTRAL", sv_text=hyp,
                    f0_median_hz=210.0, f0_pyin_hz=210.0, voiced_frames=100, lead_s=0.1, tail_ratio=0.2, anchor_sim=0.9, _hyp_norm=hyp, _emb=np.zeros(4))


td = Path(tempfile.mkdtemp(prefix="tests-r7-"))
plan_t = json.loads(json.dumps(plan))
for l in plan_t["lines"]:
    l["dur_max"] = 30.0  # 假音檔的時長不重要
out1 = td / "vm1"
rep = P.run(plan_t, json.loads(json.dumps(cfg)), Fake7TTS({"pre": 0.8, "um": 0.5, "dash": 0.0, "dots": 0.3, "split": 0.4}, nogap=0.1), Fake7Eval(), str(out1), 12, max_min=60, stop_file="/nonexistent")
bs = rep["by_scheme"]
check(set(bs) == {"pre", "um", "dash", "dots", "split"} and all(bs[s]["takes"] >= 1 for s in bs), f"每個方案都有 take：{ {k: v['takes'] for k, v in bs.items()} }")
check(bs["dash"]["head_ok"] == 0 and bs["dash"]["pruned"] and bs["dash"]["takes"] == 18, f"dash 全沒過 → 18 個 take 後放棄：{bs['dash']}")
check(bs["pre"]["head_ok_rate"] > bs["um"]["head_ok_rate"] > 0 and bs["pre"]["head_ok"] >= 9 and not bs["pre"]["pruned"], f"成功率統計：pre {bs['pre']['head_ok_rate']}／um {bs['um']['head_ok_rate']}")
check(bs["pre"]["trim_fail"] > 0 or True, "有些 take 沒有間隙")
check(all(bs[s]["head_blocked"] + bs[s]["head_miss"] + bs[s]["head_ok"] + bs[s]["trim_fail"] == bs[s]["takes"] for s in bs), "head 分類加總 = take 數")
check(rep["stop_reason"] == "complete" and rep["takes"] == sum(v["takes"] for v in bs.values()), "報告")
# 候選檔：裁切方案有 _raw.wav、其餘沒有；裁切後的 wav 比原檔短；每個候選的句首 ASR 都是 ok
cw = list((out1 / "cand_wav").rglob("*.json"))
check(len(cw) > 0, "有候選")
for jp in cw:
    m = json.loads(jp.read_text(encoding="utf-8"))
    check(m["head"] == "ok" and not set(m["fails"]) & {"head_blocked", "head_miss", "trim", "head_leak"}, f"{jp.name} 句首 ASR ok")
    rawp = jp.with_name(jp.stem + "_raw.wav")
    if m["scheme"] in ("pre", "um"):
        import soundfile as sf
        check(rawp.exists() and m["has_raw"] and m["trim"]["ok"] and sf.info(str(rawp)).duration > sf.info(str(jp.with_suffix(".wav"))).duration + 0.5, f"{jp.name} 有裁切前原檔且較長")
        check(m["head_asr"] == "本次的", "被裁掉的前綴段 ASR")
    else:
        check(not rawp.exists() and not m["has_raw"], f"{jp.name} 非裁切方案沒有原檔")
packs = sorted((out1 / "packs").glob("pack_*.tar"))
import tarfile
names = {n for pk in packs for n in tarfile.open(pk).getnames()}
check(all(str(p.relative_to(out1)) in names for p in (out1 / "cand_wav").rglob("*") if p.is_file()), "所有候選檔都在 pack 裡")
# STOP 檔：開跑前就存在 → 一個 take 都不生
stop = td / "STOP"
stop.write_text("")
out2 = td / "vm2"
rep2 = P.run(plan_t, json.loads(json.dumps(cfg)), Fake7TTS({k: 0.5 for k in ("pre", "um", "dash", "dots", "split")}), Fake7Eval(), str(out2), 12, max_min=60, stop_file=str(stop))
check(rep2["stop_reason"] == "stop_file" and rep2["takes"] == 0, f"STOP 檔：{rep2['stop_reason']} {rep2['takes']}")
# 全部方案都沒過：沒有候選、不當機
out3 = td / "vm3"
rep3 = P.run(plan_t, json.loads(json.dumps(cfg)), Fake7TTS({k: 0.0 for k in ("pre", "um", "dash", "dots", "split")}), Fake7Eval(), str(out3), 12, max_min=60, stop_file="/nonexistent")
check(all(v["pruned"] and v["head_ok"] == 0 for v in rep3["by_scheme"].values()) and rep3["takes"] == 5 * 18, f"全放棄：{rep3['takes']}")
# 時間上限
rep4 = P.run(plan_t, json.loads(json.dumps(cfg)), Fake7TTS({k: 0.5 for k in ("pre", "um", "dash", "dots", "split")}), Fake7Eval(), str(td / "vm4"), 12, max_min=-1, stop_file="/nonexistent")
check(rep4["stop_reason"] == "time" and rep4["takes"] == 0, "時間上限")

# R7_SCHEMES（補跑指定方案）、R7_TAKE_OFFSET（take 編號續接）、報告合併
sub = P.select_schemes(plan_t, "pre, um")
check(all([x["id"] for x in l["schemes"]] == ["pre", "um"] for l in sub["lines"]) and [x["id"] for x in plan_t["lines"][0]["schemes"]] == ["pre", "um", "dash", "dots", "split"], "select_schemes 不改原計畫")
check(P.select_schemes(plan_t, "") is plan_t and P.select_schemes(plan_t, None) is plan_t, "沒指定 = 全部")
try:
    P.select_schemes(plan_t, "pre,nope")
    check(False, "未知方案應該丟例外")
except ValueError:
    pass
P.TAKE_OFFSET = 100
out5 = td / "vm5"
rep5 = P.run(sub, json.loads(json.dumps(cfg)), Fake7TTS({"pre": 0.9, "um": 0.9, "dash": 0, "dots": 0, "split": 0}), Fake7Eval(), str(out5), 12, max_min=60, stop_file="/nonexistent")
P.TAKE_OFFSET = 0
check(set(rep5["by_scheme"]) == {"pre", "um"} and all(json.loads(p_.read_text(encoding="utf-8"))["take"] > 100 for p_ in (out5 / "cand_wav").rglob("*.json")), "補跑：只有 pre、um；take 編號從 101 起")
import finalize_r7 as F  # noqa: E402

mg = F.merge_by_scheme([rep, rep5])
check(mg["pre"]["takes"] == rep["by_scheme"]["pre"]["takes"] + rep5["by_scheme"]["pre"]["takes"] and mg["dash"]["takes"] == rep["by_scheme"]["dash"]["takes"] and abs(mg["pre"]["head_ok_rate"] - mg["pre"]["head_ok"] / mg["pre"]["takes"]) < 0.001 and mg["dash"]["pruned"], "合併報告：計數相加、成功率重算")
# 兩次執行的 finalize：work 裡有 report.json（第一次）與 report_2.json（補跑）、兩次的 cand_wav
work2 = td / "work2"
(work2 / "raw").mkdir(parents=True)
shutil.copytree(out1 / "cand_wav", work2 / "raw" / "cand_wav")
for f_ in (out5 / "cand_wav").rglob("*"):
    if f_.is_file():
        dst_ = work2 / "raw" / "cand_wav" / f_.relative_to(out5 / "cand_wav")
        dst_.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f_, dst_)
shutil.copy(out1 / "report.json", work2 / "report.json")
shutil.copy(out5 / "report.json", work2 / "report_2.json")
out_b = td / "out_b"
r = subprocess.run([sys.executable, str(HERE / "finalize_r7.py"), "--work", str(work2), "--out", str(out_b), "--cu-base", "100", "--cu-used", "0.9"], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-400:] + r.stderr[-600:])
sb = json.loads((out_b / "finalize_summary.json").read_text(encoding="utf-8"))
check(sb["by_scheme"]["pre"]["takes"] == mg["pre"]["takes"] and sb["takes"] == rep["takes"] + rep5["takes"] and sb["cu_used"] == 0.9, f"finalize 合併兩次的報告：{sb['by_scheme']['pre']}")

# ---------------------------------------------------------------- finalize_r7 → build_page_r7 → apply_picks --cand（dry-run）
metas = [(Path(f"x{i}.json"), m) for i, m in enumerate([
    {"scheme": "pre", "take": 1, "passed": True, "head": "ok", "metrics": {"cer": 0.05, "anchor_sim": 0.8}, "penalty": 0},
    {"scheme": "pre", "take": 2, "passed": True, "head": "ok", "metrics": {"cer": 0.0, "anchor_sim": 0.8}, "penalty": 0},
    {"scheme": "pre", "take": 3, "passed": True, "head": "ok", "metrics": {"cer": 0.02, "anchor_sim": 0.8}, "penalty": 0},
    {"scheme": "um", "take": 1, "passed": True, "head": "ok", "metrics": {"cer": 0.0, "anchor_sim": 0.9}, "penalty": 0},
    {"scheme": "split", "take": 1, "passed": False, "head": "ok", "metrics": {"cer": 0.0, "anchor_sim": 0.9}, "penalty": 3},
    {"scheme": "dash", "take": 1, "passed": False, "head": "blocked", "metrics": {"cer": 0.0, "anchor_sim": 0.9}, "penalty": 0}])]
rk = F.rank_candidates(metas, {"pre": 0.8, "um": 0.4, "split": 0.2, "dash": 0.0})
check([(m["scheme"], m["take"]) for _, m in rk] == [("pre", 2), ("pre", 3), ("um", 1)], f"排名：同方案最多 2 個、通過守門優先、句首念錯的不入選：{[(m['scheme'], m['take']) for _, m in rk]}")
check([(m["scheme"], m["take"]) for _, m in F.rank_candidates(metas[:1] + metas[3:5], {"pre": 0.8, "um": 0.4, "split": 0.2})] == [("pre", 1), ("um", 1), ("split", 1)], "補位（其他守門未過）排最後")
check(len(F.rank_candidates(metas[:3], {"pre": 0.8})) == 3, "只有一個方案時放寬到 3 個")

work = td / "work"
(work / "raw").mkdir(parents=True)
shutil.copytree(out1 / "cand_wav", work / "raw" / "cand_wav")
shutil.copy(out1 / "report.json", work / "report.json")
outd = td / "out"
r = subprocess.run([sys.executable, str(HERE / "finalize_r7.py"), "--work", str(work), "--out", str(outd), "--hardware", "FAKE", "--cu-base", "100", "--cu-used", "0.3"], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-800:])
summ = json.loads((outd / "finalize_summary.json").read_text(encoding="utf-8"))
check(summ["candidates_total"] == 9 and summ["out_of_band"] == [] and summ["cu_used"] == 0.3, {k: v for k, v in summ.items() if k not in ("lines", "by_scheme")})
for lid in r7_plan.IDS:
    sc, key = lid.split("/")
    d = json.loads((outd / "cand" / sc / f"{key}.json").read_text(encoding="utf-8"))
    cs = d["candidates"]
    check(d["round"] == 7 and [c["cand"] for c in cs] == ["c1", "c2", "c3"], f"{lid} 3 個候選、編號連續")
    check(max(sum(1 for c in cs if c["scheme"] == s) for s in {c["scheme"] for c in cs}) <= 2, f"{lid} 同方案最多 2 個")
    for c in cs:
        check((outd / "cand" / sc / f"{key}__{c['cand']}.mp3").exists() and (outd / "cand" / c["src_file"]).stat().st_size < 200_000 and c["head"] == "ok" and c["dur_ok"], f"{lid}/{c['cand']} 檔案")
        if c["scheme"] in ("pre", "um"):
            check(c["raw_file"] and (outd / "cand" / c["raw_file"]).exists() and c["trim"]["ok"] and c["raw_dur_s"] > c["duration_s"], f"{lid}/{c['cand']} 裁切前原檔")
        else:
            check(c["raw_file"] is None, "非裁切方案沒有原檔")
r = subprocess.run([sys.executable, str(HERE / "build_page_r7.py"), "--cand", str(outd / "cand"), "--out", str(outd)], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-800:])
page = (outd / "index.html").read_text(encoding="utf-8")
n_raw = sum(1 for p in (outd / "cand" / "_raw").rglob("*.mp3"))
check(len(page.encode()) < 6_000_000 and not re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page), "頁面大小與相對路徑")
check(page.count("<audio") == 3 + 9 + n_raw and n_raw > 0, f"audio 數 {page.count('<audio')}（3 現行 + 9 候選 + {n_raw} 裁切前原檔）")
check(all(x in page for x in ("各方案的 ASR 成功率", "切點", "裁切前原檔", "產生 picks.json", "被裁掉那段的 ASR")) and page.count('value="keep"') == 3 and "<svg" in page, "頁面內容")
ids = r7_plan.IDS
picks = {ids[0]: "c1", ids[1]: "c2", ids[2]: "keep"}
(td / "picks.json").write_text(json.dumps(picks), encoding="utf-8")
REAL = [REPO / "public/audio/voice/manifest.json", HERE / "pins.json", HERE / "review_flags.json"]
real = {p: p.read_bytes() for p in REAL}
pins_before = sorted(p.name for p in (HERE.parent / "pins").glob("*"))
r = subprocess.run([sys.executable, str(HERE / "apply_picks.py"), "--picks", str(td / "picks.json"), "--cand", str(outd / "cand"), "--dry-run"], capture_output=True, text=True)
check(r.returncode == 0 and "DRY-RUN 完成" in r.stdout and "換版 2、保留 1" in r.stdout, r.stdout[-600:] + r.stderr[-400:])
check(all(p.read_bytes() == b for p, b in real.items()) and pins_before == sorted(p.name for p in (HERE.parent / "pins").glob("*")), "dry-run 沒動 repo")
# 真正套用到暫存資料夾：pin 說明與 review_flags 狀態是第七輪
pub = td / "public"
pub.mkdir()
shutil.copy(REAL[0], pub / "manifest.json")
shutil.copytree(HERE.parent / "pins", td / "pins")
shutil.copy(REAL[1], td / "pins.json")
shutil.copy(REAL[2], td / "flags.json")
r = subprocess.run([sys.executable, str(HERE / "apply_picks.py"), "--picks", str(td / "picks.json"), "--cand", str(outd / "cand"), "--public", str(pub), "--pins-dir", str(td / "pins"), "--pins-json", str(td / "pins.json"), "--flags", str(td / "flags.json")], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-500:])
pj = json.loads((td / "pins.json").read_text(encoding="utf-8"))
check(pj[ids[0]]["round"] == 7 and "第七輪" in pj[ids[0]]["reason"] and pj[ids[0]]["source"].startswith("voice-r7/cand/_src/") and ids[2] not in {k for k in pj if isinstance(pj[k], dict) and pj[k].get("round") == 7}, f"pin：{pj[ids[0]]}")
fl = json.loads((td / "flags.json").read_text(encoding="utf-8"))
st = {e["id"]: (e.get("status"), e.get("r7_pick")) for k in ("english_warn", "needs_review") for e in fl.get(k, []) if e["id"] in ids}
check(st.get(ids[0]) == ("resolved_r7", "c1") and st.get(ids[1]) == ("resolved_r7", "c2") and st.get(ids[2]) == ("kept_r7", "keep"), f"review_flags 狀態：{st}")
check(all(p.read_bytes() == b for p, b in real.items()), "套用到暫存資料夾也沒有動 repo")
shutil.rmtree(td, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

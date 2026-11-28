"""第六輪補抽的本機測試（不需 GPU、不連 Colab）：python3 tests_r6.py
  * r6_plan.json：與重算結果一致；22 句、33 個方案、目標 83 個候選；每句的分類、F0、時長上限、情緒指令（無禁用字眼、無否定句）、送字方案
  * produce_r6.py 的主迴圈（用假的 TTS／評測器）：縮寫樣式 A/B 的選擇與平手規則、候選湊齊、時長守門、第二階音高指令、補位（只補軟失敗）、STOP 檔／時間上限、增量 pack
"""
import json, os, shutil, subprocess, sys, tempfile, types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "r3"))
import produce_r6 as P  # noqa: E402
import r6_plan  # noqa: E402
from r3_common import load_json, negation_hits, norm_text, prep_text  # noqa: E402

bad = 0


def check(c, msg):
    global bad
    if not c:
        bad += 1
        print("FAIL", msg)


# ---------------------------------------------------------------- 計畫
plan = json.load(open(os.path.join(HERE, "r6_plan.json"), encoding="utf-8"))
# 第六輪已套用（public/audio/voice/manifest.json 的 19 句時長已經換成新版）→ r6_plan.json 是「生成當時」的凍結紀錄：時長相關欄位（current_duration_s／dur_max／dur_basis）
# 不再和目前的 manifest 比，其餘（送字方案、情緒指令、F0、分類）仍必須與重算結果一致
_strip = lambda p: [{k: v for k, v in l.items() if k not in ("current_duration_s", "dur_max", "dur_basis")} for l in p["lines"]]  # noqa: E731
check(_strip(r6_plan.build_plan()) == _strip(json.load(open(os.path.join(HERE, "r6_plan.json"), encoding="utf-8"))), "r6_plan.json（扣掉時長欄位）與重算不一致")
cfg = load_json("voices_r3.json")
lines = r6_plan.lines_by_id()
man = json.load(open(os.path.join(HERE, "..", "..", "..", "..", "public/audio/voice/manifest.json"), encoding="utf-8"))
L = {l["id"]: l for l in plan["lines"]}
check(len(L) == 22 and [l["id"] for l in plan["lines"]] == r6_plan.ALL_IDS, "22 句（縮寫 10、www 1、音高 5、嘆氣 1、哎呀 5）")
check(sum(len(l["schemes"]) for l in plan["lines"]) == 33 and sum(s["n_want"] for l in plan["lines"] for s in l["schemes"]) == 83, "33 個方案、83 個候選")
check(all(l["id"] in lines and l["id"] in man for l in plan["lines"]), "每句都在劇本與 manifest")
check({l["kind"] for l in plan["lines"]} == {"acronym", "www", "pitch", "sigh", "hey"}, "分類")
for l in plan["lines"]:
    check(l["voice_text"] == lines[l["id"]]["voiceText"] and l["text"] == lines[l["id"]]["text"], f"{l['id']} 台詞與劇本一致")
    for s in l["schemes"]:
        check(not [w for w in cfg["banned_words"] if w in s["emotion"]] and not negation_hits(s["emotion"]), f"{l['id']}/{s['id']} 情緒指令禁用字眼／否定句：{s['emotion']}")
        if s["n_want"] != 3:
            check(l["kind"] == "hey" and s["n_want"] == 2, "哎呀句每種方案 2 個")
    if l["emotion_tier2"]:
        check(not negation_hits(l["emotion_tier2"]), l["emotion_tier2"])
    check(0 < l["dur_max"] < 12 and l["f0"][0] < l["f0"][1], l["id"])
# F0 上限（使用者指定）
for lid, cap in {"date-hare-3/a045334a4d8b": 335, "end-blackhat/9cf492ef3e9d": 335, "w6/28667a2a70cb": 270, "sq-r3/3a19c7c2b32c": 270, "end-rin/2a08cbccb4d2": 270, "sq-r1/17971bceba30": 270}.items():
    check(L[lid]["f0"][1] == cap, f"{lid} F0 上限 {cap}：{L[lid]['f0']}")
# 音高類：收斂版（保留情緒與語速、只把音高壓在穩定音域）；end-rin 補指定三句
for lid in r6_plan.PITCH:
    check("只把音高壓在穩定的" in L[lid]["schemes"][0]["emotion"] and L[lid]["emotion_tier2"].startswith(L[lid]["schemes"][0]["emotion"]), lid)
check("開頭微微一愣、害羞又嘴上逞強、吐字清楚流暢" in L["end-rin/2a08cbccb4d2"]["schemes"][0]["emotion"], "end-rin 情緒指令補三句")
# 嘆氣：hare.sad 平穩版、上限 5.5 s
check(L["sq-h3/70c378ea7166"]["dur_max"] == 5.5 and "低落坦誠但語速平穩適中、句尾乾淨收尾" in L["sq-h3/70c378ea7166"]["schemes"][0]["emotion"], "sq-h3")
emap = json.load(open(os.path.join(HERE, "emotion_map.json"), encoding="utf-8"))
check(emap["faces"]["hare"]["sad"] == "低落坦誠但語速平穩適中、句尾乾淨收尾。", "hare.sad 已改")
# 哎呀：5 句、3 種方案（cb 另加咦）、情緒指令沒有「語速從容」
for lid in r6_plan.HEY:
    ids = [s["id"] for s in L[lid]["schemes"]]
    check(ids == (["eiya", "ya", "drop", "yi"] if lid.endswith("cb6530dfb4af") else ["eiya", "ya", "drop"]), f"{lid} 方案：{ids}")
    body = lines[lid]["voiceText"][len("哎呀，"):]
    for s in L[lid]["schemes"]:
        check("語速從容" not in s["emotion"] and "開心驚喜、輕快明朗、起音俐落" in s["emotion"] or (s["id"] == "yi" and "回憶中帶著疑惑" in s["emotion"] and "語速從容" not in s["emotion"]), f"{lid}/{s['id']}：{s['emotion']}")
        check(s["ref"] == body and s["src"] == {"eiya": "欸呀！", "ya": "呀！", "drop": "", "yi": "咦，"}[s["id"]] + body, f"{lid}/{s['id']} 送字：{s['src']}")
        check(s["lead_ignore"] == (s["id"] != "drop"), "drop 方案用嚴格比對，其餘忽略句首語氣詞")
# 時長上限：同角色同字數中位數 × 1.6（凍結紀錄的內部一致性：dur_max = 中位數 × 1.6、樣本數 ≥ 4；不再用目前的 manifest 重算，見上面的說明）
for l in plan["lines"]:
    if l["kind"] == "sigh":
        continue
    b = l["dur_basis"]
    check(abs(b["median_s"] * 1.6 - l["dur_max"]) < 0.02 and b["samples"] >= 4 and b["factor"] == 1.6, f"{l['id']} dur_max 與 dur_basis 一致：{l['dur_max']} vs {b}")
check(len(plan["style_test_ids"]) == 9 and "w4/5a2482e27e35" not in plan["style_test_ids"], "縮寫樣式 A/B 用 SEO／AEO 句（9 句）")

# ---------------------------------------------------------------- 縮寫樣式的選擇
st = {"space": {"heard": 3, "total": 10, "passed": 5, "takes": 9}, "comma": {"heard": 7, "total": 10, "passed": 4, "takes": 9}}
check(P.choose_style(st)[0] == "comma", "聽到的比例高者勝")
st["comma"]["heard"] = 3
check(P.choose_style(st)[0] == "space", "同分比通過率")
st["comma"]["passed"] = 5
check(P.choose_style(st)[0] == "space", "全部同分選空白")
st["comma"]["passed"] = 6
check(P.choose_style(st)[0] == "comma", "通過率高者勝")
check(abs(P.trim_duration(np.concatenate([np.zeros(1000), 0.3 * np.ones(2400), np.zeros(5000)]).astype(np.float32), 24000) - 0.1) < 1e-6 and P.trim_duration(np.zeros(100, dtype=np.float32), 24000) == 0.0, "trim_duration")


# ---------------------------------------------------------------- 主迴圈（假的 TTS／評測器）
from r6_fakes import FakeEval, FakeTTS  # noqa: E402


def mk_cfg():
    return json.loads(json.dumps(cfg))


def run_sim(plan_in, ev, tts=None, max_min=60, stop_file="/nonexistent", clock=None):
    out = tempfile.mkdtemp()
    tts = tts or FakeTTS()
    rep = P.run(plan_in, mk_cfg(), tts, ev, out, 12, max_min=max_min, stop_file=stop_file, clock=clock or __import__("time").time)
    return out, rep, tts


def cands(out):
    res = {}
    for dp, _, fs in os.walk(os.path.join(out, "cand_wav")):
        for f in fs:
            if f.endswith(".json"):
                d = json.load(open(os.path.join(dp, f), encoding="utf-8"))
                res.setdefault((d["id"], d["scheme"]), []).append(d)
    return res


# 1. 一切順利：comma 勝出，83 個候選湊齊、都通過、樣式一致
ev = FakeEval()
out, rep, tts = run_sim(plan, ev)
c = cands(out)
check(rep["stop_reason"] == "complete" and rep["style"] == "comma", f"comma 勝：{rep['stop_reason']} {rep['style']} {rep['style_info']}")
check(rep["passed"] == 83 and rep["filled"] == 0 and rep["short"] == [], f"83 個候選：{rep['passed']} {rep['short']}")
check(sum(len(v) for v in c.values()) == 83 and all(len(v) == (2 if k[0] in r6_plan.HEY else 3) for k, v in c.items()), "每個方案湊齊（哎呀句每種 2、其餘 3）")
check(all(d["passed"] and d["trim_s"] <= d["dur_max"] and not d["fails"] for v in c.values() for d in v), "全部通過且時長 ≤ dur_max")
for k, v in c.items():
    if L[k[0]]["kind"] in ("acronym", "www"):
        check(all(d["style"] == "comma" and ("、" in d["text_tts"]) for d in v), f"{k} 縮寫句都用選定的樣式：{[d['text_tts'] for d in v][:1]}")
    else:
        check(all(d["style"] is None for d in v), f"{k} 非縮寫句沒有樣式")
check(all(os.path.exists(os.path.join(out, "cand_wav", d["id"].split("/")[0], f"{d['id'].split('/')[1]}__{d['scheme']}__t{d['take']:02d}.wav")) for v in c.values() for d in v), "wav 都在")
packs = sorted(os.listdir(os.path.join(out, "packs")))
import tarfile
names = set()
for p in packs:
    with tarfile.open(os.path.join(out, "packs", p)) as t:
        names |= {m.name for m in t.getmembers()}
check(len([n for n in names if n.endswith(".wav")]) == 83, f"pack 內含 83 個 wav：{len(names)}")
check(rep["style_info"]["comma"]["heard_rate"] > rep["style_info"]["space"]["heard_rate"] and len(rep["style_takes"]) > 0 and all(t["style"] in ("space", "comma") for t in rep["style_takes"]), "樣式 A/B 明細")
# 樣式 A/B：前兩輪 SEO／AEO 句兩種樣式各 2 個 take
nt = {}
for t in rep["style_takes"]:
    nt[(t["id"], t["style"])] = nt.get((t["id"], t["style"]), 0) + 1
check(len(nt) == 18 and set(nt.values()) == {2}, f"每句每種樣式 2 個 take：{nt}")
# 候選的 TTS 文字：SEO 句與 www 句真的展開了；哎呀句用對應方案
sent = [it["text_tts"] for it, _ in tts.calls]
check(any(t.startswith("欸呀！") for t in sent) and any(t.startswith("呀！") for t in sent) and any(t.startswith("咦，") for t in sent) and any(t.startswith("连校友会") for t in sent), "哎呀句的 4 種送字")
check(any("W、W、W" in t for t in sent) and all("SEO" not in t for t in sent if "评审" in t) and not any("W W W" in t for t in sent), "www／SEO 展開成選定的樣式")
check(not any("哎呀" in it["text_tts"] for it, _ in tts.calls), "不再送「哎呀」")

# 2. 樣式 A/B：空白較好 → space；平手 → space
out, rep, _ = run_sim(plan, FakeEval({"space": 0.95, "comma": 0.2}))
check(rep["style"] == "space", rep["style_info"])
out, rep, tts = run_sim(plan, FakeEval({"space": 1.0, "comma": 1.0}, noise=False))
check(rep["style"] == "space" and any("S E O" in it["text_tts"] for it, _ in tts.calls), "平手選空白")

# 3. 時長守門：太長的 take 永遠不會成為候選；全部都太長 → 沒有候選也沒有補位（長度是軟失敗，會被補位——見下）
long_tts = FakeTTS(dur_fn=lambda it: 30.0 if "巡逻" in it["text_tts"] else 0.5 + 0.2 * len(it["text_tts"]))
out, rep, _ = run_sim(plan, FakeEval(), tts=long_tts)
c = cands(out)
sl = c.get(("sq-r3/3a19c7c2b32c", "main"), [])
check(all(not d["passed"] and "dur_guard" in d["fails"] for d in sl), "太長的 take 不算通過，只能當補位")
check(rep["passed"] == 80 and rep["filled"] == 3 and rep["short"] and rep["short"][0]["slot"] == "sq-r3/3a19c7c2b32c#main", f"短缺：{rep['passed']} {rep['filled']} {rep['short']}")

# 4. 音高類：連續 f0_high → 第二階指令之後才通過
fe = FakeEval(f0_high_until_tier2=["w6/28667a2a70cb"])
FakeEval._ref_of = {"w6/28667a2a70cb": prep_text(L["w6/28667a2a70cb"]["voice_text"], plan["dot_style"])}
out, rep, tts = run_sim(plan, fe)
c = cands(out)["w6/28667a2a70cb", "main"]
check(len(c) == 3 and all(d["tier"] == 2 and d["passed"] for d in c) and rep["by_line"]["w6/28667a2a70cb"]["slots"]["main"]["tier"] == 2, f"第二階：{[(d['tier'], d['passed']) for d in c]}")
check(any("偏低的位置" in it["instruct"] for it, _ in tts.calls) and rep["by_line"]["w6/28667a2a70cb"]["slots"]["main"]["tries"] >= 4 + 3, "第二階是在 ≥ 4 個 take、≥ 3 次 f0_high 之後才啟用")
FakeEval._ref_of = {}

# 5. 補位：全部 CER 失敗 → 補最接近的失敗版（passed=false，filler）；硬失敗（粵語）不補
fe = FakeEval(fail_all=["这位是"])
out, rep, _ = run_sim(plan, fe)
c = cands(out)
check(all(len(c[("sq-m1/076a06239f18", s)]) == 2 and all(not d["passed"] and d.get("filler") for d in c[("sq-m1/076a06239f18", s)]) for s in ("eiya", "ya", "drop")), "CER 失敗的方案補位")
check(rep["filled"] == 6 and rep["passed"] == 83 - 6, (rep["filled"], rep["passed"]))
fe = FakeEval(hard_fail=["这位是"])
out, rep, _ = run_sim(plan, fe)
c = cands(out)
check(("sq-m1/076a06239f18", "eiya") not in c and rep["filled"] == 0 and len(rep["short"]) == 3, "粵語（硬失敗）不補位")

# 6. 時間上限與 STOP 檔：用假時鐘，每次呼叫 +20 秒
t = [0.0]
def fake_clock():
    t[0] += 20.0
    return t[0]
out, rep, _ = run_sim(plan, FakeEval(), max_min=3, clock=fake_clock)
check(rep["stop_reason"] == "time" and rep["style"] in ("space", "comma") and os.path.exists(os.path.join(out, "report.json")), f"時間上限收尾：{rep['stop_reason']}")
stop = os.path.join(tempfile.mkdtemp(), "STOP")
open(stop, "w").close()
out, rep, tts = run_sim(plan, FakeEval(), stop_file=stop)
check(rep["stop_reason"] == "stop_file" and not tts.calls and rep["takes"] == 0, "STOP 檔：一批都不跑")


# 8. 補抽（top-up）：只做湊不滿的方案、固定縮寫樣式（不做 A/B）、take 編號 ≥ 101
top = json.load(open(os.path.join(HERE, "r6_topup_plan.json"), encoding="utf-8"))
check(top["fixed_style"] == "comma" and top["take_offset"] == 100 and [l["id"] for l in top["lines"]] == ["prologue/ff0cf7ca858e", "w6/28667a2a70cb", "sq-r3/3a19c7c2b32c", "sq-m1/cb6530dfb4af"] and sum(s["n_want"] for l in top["lines"] for s in l["schemes"]) == 8, "topup 計畫")
check(not negation_hits(top["lines"][1]["schemes"][0]["emotion"]) and not [w for w in cfg["banned_words"] if w in top["lines"][1]["schemes"][0]["emotion"]], "topup 情緒指令")
out, rep, tts = run_sim(top, FakeEval(noise=False))
c = cands(out)
check(rep["style"] == "comma" and rep["passed"] == 8 and all(d["take"] > 100 and d["style"] in ("comma", None) for v in c.values() for d in v) and not any("S E O" in it["text_tts"] for it, _ in tts.calls), f"topup：{rep['passed']} {rep['style']}")
check(rep["style_info"] is None and len(rep["style_takes"]) == 0, "topup 不做樣式 A/B")

# 7. 本機不需要的東西別被引進：produce_r6 不讀 HF token、不印環境變數
src = open(os.path.join(HERE, "produce_r6.py"), encoding="utf-8").read()
check("HF_TOKEN" not in src and "hf_token" not in src.lower() and "os.environ" in src, "produce_r6 不碰 token")
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

"""第六輪補抽計畫（本機）：Gemini 實聽 147 檔，判定 21 句要重抽。這個腳本把每句的「送進 TTS 的文字方案、情緒指令、F0 上限、時長上限、要幾個候選」
寫成 r6_plan.json，VM 端的 produce_r6.py 照這份計畫生成；單元測試（tests_r6.py）也檢查這份計畫。

用法：python3 r6_plan.py            # 重新產生 r6_plan.json（以目前的 voice-lines.json、manifest.json、emotion_map.json 為準）
      python3 r6_plan.py --check    # 只檢查現有 r6_plan.json 與重算的結果一致

分類（kind）：
  acronym  縮寫念錯（SEO 念成 ICU、AEO 念成「哎呦」、INP 念成 IMP）→ 文字前處理展開字母；樣式（空白／頓號）先用 SEO／AEO 句的 ASR 結果二選一
  www      www 漏念 → 展開成 W W W（樣式沿用上面選的）
  pitch    音高刺耳 → 情緒指令改用收斂版（保留情緒與語速，只把音高壓在穩定中音域）；連續 f0_high 失敗後再加一層「音高偏低」的第二階
  sigh     晴「小時候，老師常說…」嘆氣拖沓 → hare.sad 改成平穩版、時長上限 5.5 秒
  hey      圖書館員「哎呀」開頭 → 每句 3 種送字方案（欸呀！／呀！／拿掉），cb6530dfb4af 另加「咦，」；情緒指令拿掉「語速從容」

時長守門：任何候選的（去頭尾靜音後）時長不可超過「同角色、字數相近句子」的現行成品時長中位數 × 1.6（相近 = 去標點後字數差 ≤ 2；樣本少於 4 就逐步放寬 ±1）。
  sq-h3/70c378ea7166 直接上限 5.5 秒。
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "r3"))
from emotion import emotion_for, load_map, soft_emotion  # noqa: E402
from r3_common import banned_hits, load_json, norm_text, prep_text  # noqa: E402

PLAN = HERE / "r6_plan.json"
N_WANT = 3  # 每句要拿到幾個通過守門的候選
DUR_FACTOR = 1.6
SIGH_DUR_MAX = 5.5
LOW_PITCH = "整句音高放在偏低的位置、聲音沉穩圓潤。"  # pitch／www 的第二階：連續 f0_high 失敗後才加

# 句子分類（sceneId/key）。順序即試聽頁的順序。
ACRONYM = ["festival/87befd36491a", "festival/a100a77df946", "festival/af3037071ad0", "prologue/c587b685729c", "prologue/ff0cf7ca858e", "w4/82634510a82b", "prologue/b4366dd1deb6", "festival/daea77960c5b", "prologue/60ad7e916ee1", "w4/5a2482e27e35"]
WWW = ["sq-r1/17971bceba30"]
PITCH = ["date-hare-3/a045334a4d8b", "end-blackhat/9cf492ef3e9d", "w6/28667a2a70cb", "sq-r3/3a19c7c2b32c", "end-rin/2a08cbccb4d2"]
SIGH = ["sq-h3/70c378ea7166"]
HEY = ["sq-m1/9e97af91dfa1", "sq-m1/c4dc84c8a3b7", "sq-m1/076a06239f18", "sq-m1/d9cbb0adbecc", "sq-m1/cb6530dfb4af"]
ALL_IDS = ACRONYM + WWW + PITCH + SIGH + HEY
# 縮寫樣式 A/B 只用有 SEO／AEO 的句子（GEO 的 ASR 常誤寫成「集郵」不能拿來判斷；LCP／INP 句不參與，只跟著選好的樣式走）
STYLE_TEST_IDS = [i for i in ACRONYM if i not in ("w4/5a2482e27e35",)]
STYLE_TEST_LABEL = {"SEO": ["festival/87befd36491a", "festival/a100a77df946", "festival/af3037071ad0", "prologue/c587b685729c", "prologue/ff0cf7ca858e", "w4/82634510a82b"], "AEO": ["prologue/b4366dd1deb6", "festival/daea77960c5b", "prologue/60ad7e916ee1", "prologue/ff0cf7ca858e"]}

HEY_PREFIX = "哎呀，"
HEY_SCHEMES = [("eiya", "欸呀！", "欸呀！"), ("ya", "呀！", "呀！"), ("drop", "", "")]  # (方案 id, 送字前綴, 說明)
HEY_EMO_OLD = "語速從容，"
HEY_EMO_NEW = "開心驚喜、輕快明朗、起音俐落，"
HEY_EMO_RECALL = "回憶中帶著疑惑、輕快明朗、起音俐落，"
HEY_MOD = "開頭「哎呀」輕快驚喜、語氣上揚明快。"
WHO_C587 = "「白鷺凜」三個字逐字念得清楚。"
WWW_ADD = "句尾的「W W W」三個字母逐個念清楚。"
BLUSH_ADD = "開頭微微一愣、害羞又嘴上逞強、吐字清楚流暢。"


def lines_by_id():
    return {f"{l['sceneId']}/{l['key']}": l for l in json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]}


def who_of(ln):
    return ln.get("name") or ln["speaker"]


def nchar_of(ln, dot_style):
    return len(norm_text(prep_text(ln["voiceText"], dot_style)))


def dur_limit(lid, lines, man, dot_style):
    """同角色、字數相近的現行成品時長中位數 × 1.6。回傳 (上限秒, 依據)。"""
    ln = lines[lid]
    who, n = who_of(ln), nchar_of(ln, dot_style)
    pool = [(nchar_of(l, dot_style), man[i]["duration"]) for i, l in lines.items() if i != lid and who_of(l) == who and i in man]
    for w in (2, 3, 4, 5, 6, 8, 12):
        near = [d for c, d in pool if abs(c - n) <= w]
        if len(near) >= 4:
            med = statistics.median(near)
            return round(med * DUR_FACTOR, 2), {"nchar": n, "window": w, "samples": len(near), "median_s": round(med, 2), "factor": DUR_FACTOR}
    med = statistics.median(d for _, d in pool)
    return round(med * DUR_FACTOR, 2), {"nchar": n, "window": None, "samples": len(pool), "median_s": round(med, 2), "factor": DUR_FACTOR}


def build_plan():
    cfg = load_json("voices_r3.json")
    smap = json.loads((HERE / "speaker_map.json").read_text(encoding="utf-8"))
    emap = load_map()
    lines = lines_by_id()
    man = json.loads((REPO / "public/audio/voice/manifest.json").read_text(encoding="utf-8"))
    voices = {v["id"]: v for v in cfg["voices"]}
    dot_style = cfg.get("dot_style", "dot")
    out = []
    for lid in ALL_IDS:
        ln = lines[lid]
        sp = ln["speaker"]
        if sp == "npc":
            ent = smap["npcs"][ln["name"]]
            vid = ent["voice"]
        else:
            ent, vid = None, smap["speakers"][sp]
        v = voices[vid]
        f0 = list(ent["f0"]) if ent and ent.get("f0") else list(v["f0"])
        emo, trace = emotion_for(emap, sp, ln["face"], ln["voiceText"], ln.get("name"))
        kind = "acronym" if lid in ACRONYM else "www" if lid in WWW else "pitch" if lid in PITCH else "sigh" if lid in SIGH else "hey"
        dmax, basis = dur_limit(lid, lines, man, dot_style)
        item = {"id": lid, "kind": kind, "speaker": sp, "npc": ln.get("name"), "face": ln["face"], "voice": vid, "f0": f0, "text": ln["text"], "voice_text": ln["voiceText"], "emotion_trace": trace,
                "current_duration_s": man[lid]["duration"], "dur_max": dmax, "dur_basis": basis, "max_takes": 12, "emotion_tier2": None, "style_test": lid in STYLE_TEST_IDS}
        if kind == "acronym":
            item["schemes"] = [{"id": "main", "src": ln["voiceText"], "ref": ln["voiceText"], "lead_ignore": False, "n_want": N_WANT, "emotion": emo + (WHO_C587 if lid == "prologue/c587b685729c" else "")}]
        elif kind == "www":
            item["schemes"] = [{"id": "main", "src": ln["voiceText"], "ref": ln["voiceText"], "lead_ignore": False, "n_want": N_WANT, "emotion": emo + WWW_ADD}]
            item["emotion_tier2"] = emo + WWW_ADD + LOW_PITCH
            item["max_takes"] = 16
        elif kind == "pitch":
            soft = soft_emotion(emap, sp, ln["face"], ln["voiceText"], ln.get("name"))
            if lid == "end-rin/2a08cbccb4d2":
                soft += BLUSH_ADD
            item["schemes"] = [{"id": "main", "src": ln["voiceText"], "ref": ln["voiceText"], "lead_ignore": False, "n_want": N_WANT, "emotion": soft}]
            item["emotion_tier2"] = soft + LOW_PITCH
            item["max_takes"] = 16
        elif kind == "sigh":
            item["dur_max"], item["dur_basis"] = SIGH_DUR_MAX, {"fixed": True, "note": "使用者指定上限 5.5 秒（現行成品 8.19 秒）"}
            item["schemes"] = [{"id": "main", "src": ln["voiceText"], "ref": ln["voiceText"], "lead_ignore": False, "n_want": N_WANT, "emotion": emo}]
        else:  # hey
            assert ln["voiceText"].startswith(HEY_PREFIX), lid
            body = ln["voiceText"][len(HEY_PREFIX):]
            assert HEY_EMO_OLD in emo and HEY_MOD in emo, emo
            new = emo.replace(HEY_EMO_OLD, HEY_EMO_NEW)
            schemes = []
            for sid, pre, _ in HEY_SCHEMES:
                e = new.replace("「哎呀」", f"「{pre.rstrip('！')}」") if pre else new.replace(HEY_MOD, "")
                schemes.append({"id": sid, "src": pre + body, "ref": body, "lead_ignore": sid != "drop", "n_want": 2, "emotion": e})
            if lid == "sq-m1/cb6530dfb4af":  # 回憶疑惑的語氣：第 4 種方案「咦，」
                e = emo.replace(HEY_EMO_OLD, HEY_EMO_RECALL).replace("開頭「哎呀」輕快驚喜、語氣上揚明快。", "開頭「咦」帶著疑惑、語氣上揚。")
                schemes.append({"id": "yi", "src": "咦，" + body, "ref": body, "lead_ignore": True, "n_want": 2, "emotion": e})
            item["schemes"] = schemes
            item["max_takes"] = 8  # 每個方案
        out.append(item)
    for it in out:
        for s in it["schemes"]:
            hit = banned_hits(s["emotion"], cfg["banned_words"])
            assert not hit, (it["id"], hit)
    return {"version": 6, "n_want": N_WANT, "styles": ["space", "comma"], "style_test_ids": STYLE_TEST_IDS, "style_test_acronyms": STYLE_TEST_LABEL, "dot_style": dot_style, "lines": out}


# 第一次執行後湊不滿的方案（produce_r6 report.short）：只補這幾個，用第一次選定的縮寫樣式（comma），take 編號從 100 起算。
# w6/28667a2a70cb：第一輪 16 個 take 全部 f0_high（第二階「音高偏低」指令反而更高：320～423 Hz），改用「壓低音量、沉穩克制」的情緒敘述（仍是慌張辯解的語氣）。
TOPUP_STYLE = "comma"
TOPUP = {
    "prologue/ff0cf7ca858e#main": {"n_want": 3, "max_takes": 20},
    "w6/28667a2a70cb#main": {"n_want": 3, "max_takes": 24, "emotion": "慌張但克制地快速辯解，壓低音量、聲音沉穩偏低，音高維持在穩定的中低音域。", "emotion_tier2": None},
    "sq-r3/3a19c7c2b32c#main": {"n_want": 1, "max_takes": 12},
    "sq-m1/cb6530dfb4af#eiya": {"n_want": 1, "max_takes": 10},
}
TOPUP_PLAN = HERE / "r6_topup_plan.json"


def build_topup(plan):
    lines = []
    for l in plan["lines"]:
        sch = [s for s in l["schemes"] if f"{l['id']}#{s['id']}" in TOPUP]
        if not sch:
            continue
        l = json.loads(json.dumps(l))
        l["schemes"] = []
        for s in plan["lines"][[x["id"] for x in plan["lines"]].index(l["id"])]["schemes"]:
            key = f"{l['id']}#{s['id']}"
            if key not in TOPUP:
                continue
            t = TOPUP[key]
            s = dict(s, n_want=t["n_want"])
            if "emotion" in t:
                s["emotion"] = t["emotion"]
            l["schemes"].append(s)
            l["max_takes"] = t["max_takes"]
            if "emotion_tier2" in t:
                l["emotion_tier2"] = t["emotion_tier2"]
        l["style_test"] = False
        lines.append(l)
    return {**{k: v for k, v in plan.items() if k != "lines"}, "topup": True, "fixed_style": TOPUP_STYLE, "take_offset": 100, "lines": lines}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    plan = build_plan()
    txt = json.dumps(plan, ensure_ascii=False, indent=1) + "\n"
    top = json.dumps(build_topup(plan), ensure_ascii=False, indent=1) + "\n"
    if a.check:
        ok = PLAN.exists() and PLAN.read_text(encoding="utf-8") == txt and TOPUP_PLAN.exists() and TOPUP_PLAN.read_text(encoding="utf-8") == top
        print("r6_plan.json 與重算結果" + ("一致" if ok else "不一致"))
        sys.exit(0 if ok else 1)
    PLAN.write_text(txt, encoding="utf-8")
    TOPUP_PLAN.write_text(top, encoding="utf-8")
    n_sch = sum(len(l["schemes"]) for l in plan["lines"])
    n_cand = sum(s["n_want"] for l in plan["lines"] for s in l["schemes"])
    print(f"wrote {PLAN}：{len(plan['lines'])} 句、{n_sch} 個方案、目標 {n_cand} 個通過守門的候選")


if __name__ == "__main__":
    main()

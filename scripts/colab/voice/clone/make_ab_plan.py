"""第 1.5 階段「參考句 A/B」的計畫與參考音檔：產生 ab_refs.json、refs_ab/*.flac、ab_plan.json。

為什麼：Gemini 實聽 316 段（見 docs/voice-casting.md §15–§16）：複製會把錨點本身的情緒與氣息遺傳給所有句子——晴的 318 Hz 亢奮錨點讓低落句像在炫耀、未來的恐懼氣音錨點讓開心句像要哭、
翔的 107 Hz 陰鬱錨點壓平推銷與驚慌、NPC 少年 2.8 秒碎詞錨點讓短句聲調不穩、成年女性與凜的換氣被複製成句首吸氣。千尋、NPC 少女不換。
這支腳本把「現行錨點」與「替代參考句」放進同一份計畫：每個聲音的每個參考版本＝一個 arm（`<聲音>@cur`、`@alt1`、`@alt2`、`@tight`）。

arm 的參考音檔都是同一聲音設定、本專案自己用文字描述設計出的合成聲音（r2／r3 的既有 take 的原始 24 kHz WAV，轉成無損 FLAC），沒有真人錄音。
`@tight`＝現行錨點經 breath.trim_ref：裁掉偵測到的句首／句尾吸氣，再把頭尾收緊（句首留 20 ms、句尾留 60 ms），逐字稿不變。
`@cur` 的候選直接沿用第一階段試產的 c0（T=0.9）與 c2（T=0.7），不重新生成；其餘 arm 各生成 T=0.9 與 T=0.7 兩個候選。

用法：python3 make_ab_plan.py            （需要 /tmp/seo-journey-audio 的原始 WAV；寫 ab_refs.json、refs_ab/、ab_plan.json）
      python3 make_ab_plan.py --check    （不需要 /tmp：檢查已提交的檔案彼此一致、選句都在 pilot_plan 與劇本裡）
"""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
AUDIO = Path("/tmp/seo-journey-audio")

# arm → (聲音, 標籤, 來源 WAV（相對 AUDIO）, 逐字稿（送進 TTS 的文字）, 白話說明)
ALT = {
    "hare_D@alt1": ("hare_D", "替代：hare_1 r0t3（259.5 Hz，「結論先說」）", "voice-r3/raw/r3_out/wav/hare_D__hare_1__r0t3.wav", "结论先说：今天要吃遍整条街！", "同一副爽朗班長嗓，音高從 318 Hz 降到約 260 Hz，不再是亢奮驚嘆句"),
    "mirai_A@alt1": ("mirai_A", "替代 1：mirai_1 r1t2（「已讀取。你比預約時間早到三分鐘。」）", "voice-r2/raw/r2_out/wav/mirai_A__A__mirai_1__r1t2.wav", "已读取。你比预约时间早到三分钟。", "冷靜平穩、沒有恐懼氣音；選角時你曾把這段誤標成「凜」並說喜歡它"),
    "mirai_A@alt2": ("mirai_A", "替代 2：mirai_2 r0t0（「星座，就像知識圖譜…」）", "voice-r2/raw/r2_out/wav/mirai_A__A__mirai_2__r0t0.wav", "星座，就像知识图谱。星与星之间，有连线。", "較長（6.3 秒）、說明口吻、沒有哭腔"),
    "npc_boy_A@alt1": ("npc_boy_A", "替代：npc_boy ref（3.5 秒完整句）", "voice-r2/raw/r2_out/wav/npc_boy_A__ref.wav", "大家好，今天天气很好，我们一起把这件事做完吧。", "完整連貫的中性句，補足現行 2.8 秒碎詞（週六。兩點。體育館。）缺的韻律"),
    "npc_woman_A@alt1": ("npc_woman_A", "替代：npc_woman_1 r0t1（「哎呀，來了來了。這位是……機器人嗎？」）", "voice-r3/raw/r3_out/wav/npc_woman_A__npc_woman_1__r0t1.wav", "哎呀，来了来了。这位是，机器人吗？", "148.8 Hz，與現行最接近、沒有疲憊嘆氣"),
    "kuro_A@alt1": ("kuro_A", "替代 1：kuro_3 B r0t0（131 Hz，同一句）", "voice-r2/raw/r2_out/wav/kuro_A__B__kuro_3__r0t0.wav", "我作文从没及格过。捷径，是我唯一的路。", "同一句話、仍深沉，但比 107 Hz 不悶（保深沉路線）"),
    "kuro_A@alt2": ("kuro_A", "替代 2：kuro ref（會明顯變亮、變年輕）", "voice-r2/raw/r2_out/wav/kuro_A__ref.wav", "大家好，今天天气很好，我们一起把这件事做完吧。", "僅供參考：輕佻熱血路線，但音色會明顯變亮"),
}
TIGHT = {"rin_A@tight": ("rin_A", "現行錨點＋收緊頭尾"), "npc_woman_A@tight": ("npc_woman_A", "現行錨點＋收緊頭尾")}
# 試聽的問題句（都在 pilot_plan.json 裡，所以 @cur 的候選＝試產的 c0／c2）：低落、開心、驚慌、推銷、極短句、含英文／縮寫
LINES = {
    "hare_D": [("sq-h3/3c3d6efd7991", "低落（炫耀感）"), ("sq-h1/787f9eccd394", "低落（難過）"), ("end-hare/6b99d348ea91", "長句：低落轉激動"), ("sq-h2/8de0b4140742", "低落短句（曾飆到 363–392 Hz）"),
               ("sq-h3/f7077a263e08", "短句"), ("w2/982258f73931", "驚喜"), ("sq-h3/54c85f070d54", "含 FAQ"), ("festival/cd5395a6398d", "句首 AEO")],
    "mirai_A": [("end-mirai/616f8bb7bcb3", "開心（像要哭）"), ("sq-m3/bde2097f91ff", "低落、自我懷疑"), ("festival/e30d0f29ba97", "句首 GEO"), ("date-mirai-3/e90d799a5f9e", "驚訝"),
                ("sq-m2/91a8d556abce", "短句（偏高發細）"), ("date-mirai-2/a0e7ca0d826c", "極短疑問「……我？」"), ("w5/986cba77533b", "含 GEO 的長說明句"), ("end-mirai/7bf5bc0f6d87", "口頭禪「已讀取」")],
    "npc_boy_A": [("sq-h2/d4e9eb68d7dc", "「嗯。」"), ("sq-h2/275fe0fc0025", "兩字「櫻丘。」（曾念成銀球）"), ("sq-h2/c079448d054d", "短句"), ("sq-h2/f44af9f90f92", "四段短語"),
                  ("sq-m2/fa2b4dfb0eed", "激動（天文社社長）"), ("sq-m2/4f5bf4196c6f", "激動＋英文 Disallow"), ("sq-m2/e21e090ffdce", "激動、長句"), ("sq-m2/639fe91f7e1b", "含 GPTBot／OpenAI")],
    "npc_woman_A": [("sq-m1/0795a06ff22c", "「哎呀」開頭＋數字"), ("sq-m1/cb6530dfb4af", "「哎呀」開頭（回想）"), ("sq-m1/c4dc84c8a3b7", "「哎呀」開頭、破折號收尾"), ("sq-m1/d9cbb0adbecc", "「哎呀」開頭（鬆一口氣）"),
                    ("sq-m1/5147698e70c6", "省略號停頓的問句"), ("sq-m1/94f5ea052995", "長句、數字與地址（曾結巴）"), ("sq-m1/9ee689072998", "數字（1985）")],
    "kuro_A": [("end-blackhat/62a21f83deac", "驚慌"), ("sq-x1/d04c42b75ed0", "推銷＋AI"), ("w4/32120da6f63c", "招牌推銷（「千條外連加」）"), ("sq-x1/b8530c8fe863", "長句：嘴硬"),
               ("sq-x1/55212c7ea264", "短句"), ("sq-x1/b878f9eeb5a7", "短句（曾過低發悶）"), ("end-blackhat/d26e92f9e606", "低落、含「學姊」"), ("sq-x1/ee9ededa8a0d", "低落短句")],
    "rin_A": [("end-rin/5adca69f913d", "害羞激動（曾被壓平）"), ("date-rin-3/9747da8ad654", "短句（曾飆高發尖）"), ("festival/87befd36491a", "句首 SEO"), ("festival/a100a77df946", "句首 SEO（嚴肅）"),
              ("end-blackhat/8258a8a74158", "憤怒短句"), ("w4/20a89ba76282", "含 LCP 的長說明句"), ("sq-r3/9dc0951d8f4f", "低落、書名號"), ("date-rin-2/edbc07d0b912", "低落、說理")],
}
INTRO = {
    "hare_D": "晴：低落句聽起來還像在炫耀嗎？極短句還會尖到刺耳嗎？（現行錨點是 318 Hz 的亢奮驚嘆句；替代句降到約 260 Hz。）",
    "mirai_A": "未來：開心句（「我為『別人的引用』而高興」）還像要哭嗎？教學句還怯怯的嗎？低落句有沒有因此變平淡？（現行錨點帶恐懼氣音；兩個替代句都是冷靜口吻。）",
    "npc_boy_A": "NPC 少年：極短句（「嗯。」「櫻丘。」）聲調穩了嗎？激動的天文社社長有沒有比較有勁？英文（Disallow、GPTBot）還會糊掉嗎？（現行錨點只有 2.8 秒的碎詞。）",
    "npc_woman_A": "NPC 成年女性：「哎呀」開頭的句子還有大嘆氣、大吸氣嗎？音色還像同一位長輩嗎？（現行錨點的嘆氣被複製進約半數候選；「收緊頭尾」是同一段錄音把尾端衰減裁掉。）",
    "kuro_A": "翔：推銷與驚慌句還是冷酷旁白嗎？深沉感還在嗎？（現行 107 Hz 偏陰鬱；替代 1 同一句話、131 Hz；替代 2 會明顯變亮——你要的是哪一種翔？）",
    "rin_A": "凜：句首（尤其 SEO 評審三句）還有明顯吸氣嗎？害羞句還有起伏嗎？（凜不換身分，只比較「現行錨點」與「同一段收緊頭尾」。）",
}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16]


def build():
    import soundfile as sf

    import breath

    refs = json.loads((HERE / "refs.json").read_text(encoding="utf-8"))["voices"]
    out = {}
    (HERE / "refs_ab").mkdir(exist_ok=True)
    for v, m in refs.items():
        if v not in LINES:
            continue
        w, sr = sf.read(HERE / m["file"], dtype="int16")
        f = HERE / "refs_ab" / f"{v}@cur.flac"
        sf.write(f, w, sr, format="FLAC", subtype="PCM_16")
        out[f"{v}@cur"] = {"voice": v, "arm": "cur", "label": "現行錨點（" + m["source"] + "）", "note": "使用者選定的那段錄音", "file": f"refs_ab/{v}@cur.flac", "sample_rate": sr, "duration_s": round(len(w) / sr, 3), "ref_text": m["ref_text"], "source": m["source"], "trim": None}
    for arm, (v, label, src, text, note) in ALT.items():
        w, sr = sf.read(AUDIO / src, dtype="int16")
        # 頭尾的明顯吸氣／嘆氣：偵測到就裁（breath.strip）；乾淨的原樣保留（alt 不做「收緊」，才能和現行錨點公平比）
        wf, info = breath.strip(w.astype(np.float32) / 32768, sr)
        w2 = np.round(wf * 32768).astype(np.int16)
        f = HERE / "refs_ab" / f"{arm}.flac"
        sf.write(f, w2, sr, format="FLAC", subtype="PCM_16")
        out[arm] = {"voice": v, "arm": arm.split("@")[1], "label": label, "note": note, "file": f"refs_ab/{arm}.flac", "sample_rate": sr, "duration_s": round(len(w2) / sr, 3), "ref_text": text, "source": src, "source_sha256": sha(AUDIO / src),
                    "trim": {"lead_breath_trimmed_s": info["lead"]["trimmed"] if info.get("ok") else 0.0, "tail_breath_trimmed_s": info["tail"]["trimmed"] if info.get("ok") else 0.0}}
    for arm, (v, label) in TIGHT.items():
        w, sr = sf.read(HERE / refs[v]["file"], dtype="float32")
        t, info = breath.trim_ref(w, sr)
        w2 = np.round(t * 32768).astype(np.int16)
        f = HERE / "refs_ab" / f"{arm}.flac"
        sf.write(f, w2, sr, format="FLAC", subtype="PCM_16")
        out[arm] = {"voice": v, "arm": "tight", "label": label, "note": "同一段錄音：偵測到的句首／句尾吸氣先裁掉，再把頭尾收緊（句首留 20 ms、句尾留 60 ms）", "file": f"refs_ab/{arm}.flac", "sample_rate": sr, "duration_s": round(len(w2) / sr, 3), "ref_text": refs[v]["ref_text"],
                    "source": refs[v]["source"], "trim": {"tight_lead_cut_s": info["tight"][0], "tight_tail_cut_s": info["tight"][1], "lead_breath_trimmed_s": info["lead"]["trimmed"] if info.get("ok") else 0.0, "tail_breath_trimmed_s": info["tail"]["trimmed"] if info.get("ok") else 0.0}}
    return out


def plan(refs):
    pp = {l["id"]: l for l in json.loads((HERE / "pilot_plan.json").read_text(encoding="utf-8"))["lines"]}
    lines, problems = [], []
    for v, ls in LINES.items():
        for lid, why in ls:
            if lid not in pp:
                problems.append(f"{lid} 不在 pilot_plan.json")
                continue
            if pp[lid]["voice"] != v:
                problems.append(f"{lid} 屬於 {pp[lid]['voice']}，不是 {v}")
            lines.append({"id": lid, "voice": v, "why": why, "text": pp[lid]["text"], "tags": pp[lid]["tags"]})
    arms = {}
    for a, m in refs.items():
        arms.setdefault(m["voice"], []).append(a)
    sys.path.insert(0, str(HERE.parent / "r3"))
    from r3_common import norm_text

    for l in lines:  # 目標句不能包含某個參考句本身（複製參考句自己的內容沒有資訊量）
        hit = [a for a, m in refs.items() if m["voice"] == l["voice"] and norm_text(m["ref_text"]) and norm_text(m["ref_text"]) in norm_text(l["text"])]
        if hit:
            problems.append(f"{l['id']} 的內容包含參考句：{hit}")
    return {"_note": "A/B：每個聲音的 arm（參考版本）與試聽句。@cur 沿用試產 c0（T=0.9）與 c2（T=0.7）；其餘 arm 各生成 T=0.9、T=0.7 兩個候選。", "temperatures": [0.9, 0.7], "intro": INTRO, "arms": {v: sorted(a, key=lambda x: (x.split("@")[1] != "cur", x)) for v, a in arms.items()}, "lines": lines}, problems


def main():
    check = "--check" in sys.argv
    if check:
        refs = json.loads((HERE / "ab_refs.json").read_text(encoding="utf-8"))["arms"]
        for a, m in refs.items():
            assert (HERE / m["file"]).exists(), f"{a} 的 {m['file']} 不存在"
    else:
        refs = build()
        (HERE / "ab_refs.json").write_text(json.dumps({"_note": "A/B 的參考音檔與逐字稿（格式同 refs.json 的 voices，key＝arm id）。逐字稿已用 Paraformer 核對（VM 端 ab_refs_check.json）。", "arms": refs, "voices": refs}, ensure_ascii=False, indent=1), encoding="utf-8")
    p, problems = plan(refs)
    if problems:
        sys.exit("ab_plan 有問題：\n" + "\n".join(problems))
    path = HERE / "ab_plan.json"
    if check:
        sys.exit(0 if json.loads(path.read_text(encoding="utf-8")) == p else "ab_plan.json 與 make_ab_plan.py 不一致")
    path.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    new_arms = [a for a in refs if not a.endswith("@cur")]
    n = sum(len([a for a in p["arms"][l["voice"]] if not a.endswith("@cur")]) for l in p["lines"]) * 2
    print(f"{len(refs)} 個 arm（含 @cur）；{len(p['lines'])} 句；要生成 {n} 個候選；新 arm：{new_arms}")
    for a, m in refs.items():
        print(f"  {a:20s} {m['duration_s']:5.2f}s trim={m['trim']}")


if __name__ == "__main__":
    main()

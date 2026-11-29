"""產生 pilot_plan.json：複製模式試產每個聲音挑 8–10 句跨情緒的台詞（激動／低落／短句／含 SEO·AEO·GEO·FAQ·LCP／哎呀開頭／句首 SEO）。

選句是人工挑的（下面的 PICKS，寫了挑它的理由）；這支腳本只負責對照 scripts/audio/voice-lines.json 檢查每個 id 都存在、算出類別標籤並寫檔。
排除與參考音檔同一句的台詞（複製「參考音自己說的那句」沒有資訊量）：hare_D 的 w1/784e070e9823、kuro_A 的 sq-x1/10b5f05b0a79、mirai_A 的 date-mirai-3/0f96987f5b88、
rin_A 的 prologue/…（凜的參考句不在劇本內）、sensei_A 的 w6/07d845821838、npc_woman_A 的 sq-m1/97971c87a6ca、npc_girl_A 的 sq-h1/714ef160cb89、npc_boy_A 的 sq-h2/92d3038f31b3。

用法：python3 make_pilot_plan.py            （寫 clone/pilot_plan.json）
      python3 make_pilot_plan.py --check    （只檢查檔案與劇本一致，不寫檔）
"""

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]

PICKS = {
    "hare_D": [
        ("date-hare-1/d39dedad0e1f", "激動＋口頭禪「結論先說」"),
        ("sq-h1/787f9eccd394", "低落（難過）＋驚嘆號"),
        ("sq-h3/3c3d6efd7991", "低落、短平句"),
        ("sq-h3/f7077a263e08", "短句＋驚嘆"),
        ("sq-h2/8de0b4140742", "低落短句（省略號開頭）"),
        ("festival/cd5395a6398d", "句首 AEO＋口頭禪"),
        ("sq-h3/54c85f070d54", "含 FAQ 的問句"),
        ("w4/82634510a82b", "句中 SEO（引號內）"),
        ("end-hare/6b99d348ea91", "長句：低落轉激動、含「學姊」"),
        ("w2/982258f73931", "驚喜＋省略號停頓"),
    ],
    "rin_A": [
        ("festival/87befd36491a", "句首 SEO（festival 三句之一）"),
        ("festival/a100a77df946", "句首 SEO（festival 三句之一，嚴肅語氣）"),
        ("festival/af3037071ad0", "句首 SEO（festival 三句之一）"),
        ("date-rin-2/edbc07d0b912", "低落、說理"),
        ("end-rin/5adca69f913d", "激動（害羞辯解）"),
        ("date-rin-3/9747da8ad654", "短句（省略號開頭）"),
        ("end-blackhat/8258a8a74158", "憤怒短句"),
        ("w4/20a89ba76282", "含 LCP 的長說明句"),
        ("sq-r3/64d2c16fabea", "含 CLS 的思考句"),
        ("sq-r3/9dc0951d8f4f", "低落、書名號與數字"),
    ],
    "mirai_A": [
        ("end-mirai/7bf5bc0f6d87", "口頭禪「已讀取」＋省略號"),
        ("festival/e30d0f29ba97", "句首 GEO"),
        ("w5/986cba77533b", "含 GEO 的長說明句"),
        ("w5/fc4c78d802f8", "同時含 AEO 與 GEO"),
        ("date-mirai-3/e90d799a5f9e", "驚訝（句首驚嘆號）"),
        ("sq-m2/91a8d556abce", "短句"),
        ("date-mirai-2/a0e7ca0d826c", "極短疑問（省略號開頭）"),
        ("sq-m3/bde2097f91ff", "低落、自我懷疑"),
        ("w6/9777bf482eab", "低落＋停頓"),
        ("end-mirai/616f8bb7bcb3", "開心、少見的情緒起伏"),
    ],
    "sensei_A": [
        ("prologue/fc7a18fe0010", "含 SEO（句中）"),
        ("sq-h3/74f108eb2500", "含 FAQ"),
        ("end-bad/b34a1db30bb3", "低落（道歉）"),
        ("end-normal/18e14c7cefda", "激動（舉杯）"),
        ("sq-h3/6b4d759ccad0", "短句"),
        ("w1/14e450eed1dc", "檔名 robots.txt"),
        ("prologue/a6619acf8198", "自我介紹、長句"),
        ("w2/79c14d022a95", "長句、比喻"),
    ],
    "kuro_A": [
        ("end-blackhat/62a21f83deac", "激動（驚慌）"),
        ("end-blackhat/d26e92f9e606", "低落、含「學姊」"),
        ("sq-x1/55212c7ea264", "短句（省略號開頭）"),
        ("sq-x1/b878f9eeb5a7", "短句（省略號開頭）"),
        ("sq-x1/d04c42b75ed0", "含 AI 縮寫的激動句"),
        ("sq-x1/ee9ededa8a0d", "低落短句"),
        ("w4/32120da6f63c", "招牌台詞、激動"),
        ("sq-x1/b8530c8fe863", "長句：停頓＋驚嘆"),
        ("w6/df285d5d5fad", "低落、反省"),
    ],
    "npc_woman_A": [
        ("sq-m1/0795a06ff22c", "「哎呀」開頭＋數字"),
        ("sq-m1/cb6530dfb4af", "「哎呀」開頭（目前是 pin）"),
        ("sq-m1/c4dc84c8a3b7", "「哎呀」開頭、破折號收尾"),
        ("sq-m1/d9cbb0adbecc", "「哎呀」開頭（目前是 pin）"),
        ("sq-m1/5147698e70c6", "省略號停頓的問句"),
        ("sq-m1/2c585eda8c72", "年長者口吻"),
        ("sq-m1/94f5ea052995", "長句、數字與地址"),
        ("sq-m1/9ee689072998", "數字（1985）"),
    ],
    "npc_girl_A": [
        ("sq-h1/b3480cbb034f", "含英文單字 Recipe"),
        ("sq-h1/0d9937c65df9", "含 alt 的問句"),
        ("sq-h1/57502ddd7e70", "問句"),
        ("sq-h1/04617c763eca", "俏皮短句"),
        ("sq-h1/21feb97a2e09", "短句"),
        ("sq-h1/5cb46dde78a6", "極短句"),
        ("sq-h1/5aa566f12c99", "含「妳」（送進 TTS 改成「你」）"),
        ("sq-h1/5660334d0a84", "含引號搜尋詞"),
    ],
    "npc_boy_A": [
        ("sq-h2/d4e9eb68d7dc", "「嗯。」（極短、目前是 pin）"),
        ("sq-h2/c079448d054d", "短句（省略號開頭）"),
        ("sq-h2/aa1d3d3f23f4", "短句（省略號開頭）"),
        ("sq-h2/275fe0fc0025", "兩個字"),
        ("sq-h2/f44af9f90f92", "四段短語"),
        ("sq-m2/fa2b4dfb0eed", "激動（天文社社長）"),
        ("sq-m2/4f5bf4196c6f", "激動＋英文 Disallow"),
        ("sq-m2/e21e090ffdce", "激動、長句"),
        ("sq-m2/639fe91f7e1b", "含 GPTBot／OpenAI 的問句"),
    ],
}
REF_LINES = {"w1/784e070e9823", "sq-x1/10b5f05b0a79", "date-mirai-3/0f96987f5b88", "w6/07d845821838", "sq-m1/97971c87a6ca", "sq-h1/714ef160cb89", "sq-h2/92d3038f31b3"}


def tags_for(ln):
    t, tags = ln["voiceText"], []
    n = len(re.sub(r"[\s，。！？、…—：；「」『』“”]", "", t))
    if re.match(r"^[\s「『…—]*(SEO|AEO|GEO)", t):
        tags.append("句首縮寫")
    if re.search(r"SEO|AEO|GEO|FAQ|LCP|INP|CLS", t):
        tags.append("縮寫")
    if t.lstrip("…—「『 ").startswith("哎呀"):
        tags.append("哎呀")
    if n <= 5:
        tags.append("短句")
    if "！" in t:
        tags.append("驚嘆")
    return tags, n


def build():
    lines = {f"{l['sceneId']}/{l['key']}": l for l in json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]}
    smap = json.loads((REPO / "scripts/colab/voice/produce/speaker_map.json").read_text(encoding="utf-8"))
    out, problems = [], []
    for voice, picks in PICKS.items():
        for lid, why in picks:
            ln = lines.get(lid)
            if ln is None:
                problems.append(f"{lid} 不在劇本")
                continue
            vid = smap["speakers"][ln["speaker"]] if ln["speaker"] != "npc" else smap["npcs"].get(ln.get("name"), smap["npc_fallback"])["voice"]
            if vid != voice:
                problems.append(f"{lid} 屬於 {vid}，不是 {voice}")
            if lid in REF_LINES:
                problems.append(f"{lid} 是參考音檔自己那句")
            tags, n = tags_for(ln)
            out.append({"id": lid, "voice": voice, "why": why, "tags": tags, "nchar": n, "text": ln["voiceText"]})
    return out, problems


def main():
    out, problems = build()
    if problems:
        sys.exit("pilot_plan 有問題：\n" + "\n".join(problems))
    ids = [o["id"] for o in out]
    assert len(ids) == len(set(ids))
    path = HERE / "pilot_plan.json"
    plan = {"_note": "複製模式試產（第一階段）的選句。每句 CANDIDATES 個候選：前兩個 temperature 0.9（預設）、第三個 0.7（比較取樣溫度對一致性與咬字的影響）。", "candidates": 3, "temperatures": [0.9, 0.9, 0.7], "lines": out}
    if "--check" in sys.argv:
        cur = json.loads(path.read_text(encoding="utf-8"))
        sys.exit(0 if cur == plan else "pilot_plan.json 與選句不一致，請重新執行 make_pilot_plan.py")
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    per = {}
    for o in out:
        per[o["voice"]] = per.get(o["voice"], 0) + 1
    print(f"pilot_plan.json：{len(out)} 句 × {plan['candidates']} 候選 = {len(out) * plan['candidates']} take；每聲音 {per}")


if __name__ == "__main__":
    main()

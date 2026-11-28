"""r3_common 的本機單元測試（不需 GPU）：python3 tests_r3_common.py（需 opencc-python-reimplemented）。"""
import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from r3_common import apply_equiv, banned_hits, cer_detail, cer_equiv, cer_pinyin, digits_to_cn, gate, load_json, map_chars, negation_hits, norm_text, phrase_present, prep_text, tiny_line, to_pinyin

CASES = [
    ("你來得正好。", "你来得正好。"),
    ("妳的聲音，剛好讓麵團醒了。", "你的声音，刚好让面团醒了。"),
    ("哎呀……英文頁那個，是我翻的。", "哎呀！英文页那个，是我翻的。"),  # 第五輪：句首「哎呀」＋，／……／— → 「哎呀！」
    ("……搜不到。", "搜不到。"),
    ("……謝了。", "谢了。"),
    ("搜不到……", "搜不到。"),
    ("其實我一直在想，你是不是覺得我很吵……", "其实我一直在想，你是不是觉得我很吵。"),
    ("結論先說。我想說的是……我……", "结论先说。我想说的是，我。"),
    ("孩子，你看這個——", "孩子，你看这个。"),
    ("真的嗎……！", "真的吗！"),
    ("真的嗎…？", "真的吗？"),
    ("別、別突然講這麼溫柔的話啦！", "别，别突然讲这么温柔的话啦！"),
    ("青葉創校於 1985 年。", "青叶创校于一九八五年。"),
    ("標準答案：青葉學園、1982、青葉區青葉路四段 12 號。", "标准答案：青叶学园、一九八二、青叶区青叶路四段十二号。"),
    ("哎呀，我明明記得，是 1982。", "哎呀！我明明记得，是一九八二。"),
    ("哎呀，來了來了。這位是……機器人嗎？", "哎呀！来了来了。这位是，机器人吗？"),
    ("……哎呀，真有禮貌。", "哎呀！真有礼貌。"),
    ("孩子，哎呀你看這個。", "孩子，哎呀你看这个。"),  # 不是句首、後面也沒有停頓符號：不動
    ("可是學姊，我明明說過：流量就是正義……", "可是学姐，我明明说过：流量就是正义。"),  # 姊→姐：TTS 會把「學姊」念成「學子」
    ("凜學姊也要抱！", "凛学姐也要抱！"),
    ("……牠叫蛋塔。", "它叫蛋塔。"),
    ("正確。另外，robots.txt 是請求，不是門鎖。", "正确。另外，robots dot txt 是请求，不是门锁。"),  # 檔名／網域的「.」展開成口語
    ("補充：我昨天放了 llms.txt。", "补充：我昨天放了 llms dot txt。"),
    ("網域應為 googlebot.com 等。", "网域应为 googlebot dot com 等。"),
    ("Disallow 到底！", "Disallow 到底！"),
    ("AEO 評審夏川晴講評：結論先說，超級清楚！", "AEO 评审夏川晴讲评：结论先说，超级清楚！"),
]
bad = 0
for src, exp in CASES:
    got = prep_text(src)
    if got != exp:
        bad += 1
        print("FAIL", repr(src), "→", repr(got), "預期", repr(exp))
assert prep_text("正確。另外，robots.txt 是請求。", "點") == "正确。另外，robots 点 txt 是请求。" and prep_text("放了 llms.txt。", None) == "放了 llms.txt。"
assert map_chars("學姊妳牠") == "學姐你它" and norm_text("學姊") == norm_text("學姐") == "学姐"
assert digits_to_cn("82") == "八十二" and digits_to_cn("10") == "十" and digits_to_cn("2026") == "二零二六"

# 白名單：只在參考文字含正規詞時才換
c, ap, _ = cer_equiv(prep_text("結論先說！"), "杰伦先说")
assert c == 0 and ap, (c, ap)
c, ap, _ = cer_equiv(prep_text("今天天氣很好"), "杰伦先说")
assert c > 0.5 and not ap  # 參考不含「結論」→ 不放寬
c, ap, _ = cer_equiv(prep_text("結論！筆記要被引用，照片集別被拿去訓練！"), "杰伦筆记要被引用照片集别被拿去训练")
assert c == 0, c
c, _, _ = cer_equiv(prep_text("宇宙都向我們敞開了"), "宇宙都向我们敞开")
assert abs(c - 1 / 9) < 1e-6
# 含拉丁字母只比 CJK 部分
c, _, _ = cer_equiv(prep_text("SEO 評審白鷺凜講評"), "seo评审白鹭凛讲评")
assert c == 0, c
c, _, _ = cer_equiv(prep_text("我決定了！全擋！Disallow 到底！"), "我决定了全挡第四捞到底")
assert c == 0, c  # 英文詞被轉成中文亂字，不算錯
c, _, _ = cer_equiv(prep_text("我決定了！全擋！Disallow 到底！"), "我决定了全打第四捞到底")
assert abs(c - 1 / 8) < 1e-6, c
# 1985 轉寫成阿拉伯數字也算對
c, _, _ = cer_equiv(prep_text("創校於 1985 年"), "创校于1985年")
assert c == 0, c

cfg = load_json("voices_r3.json")
G = cfg["gates"]
V = {v["id"]: v for v in cfg["voices"]}
for vid, lines in cfg["r3_lines"].items():
    for l in lines:
        assert not banned_hits(l["emotion_instruct"], cfg["banned_words"]), (l["id"], l["emotion_instruct"])
assert sorted(banned_hits("聲音響亮，帶氣音", cfg["banned_words"])) == sorted(["響亮", "氣音"])
assert banned_hits("自然口語不結巴破音", cfg["banned_words"]) == ["破音"]  # 第四輪：不再放行否定用法，要改寫成正向描述

# ---- 否定詞 lint（第四輪）：聲音描述、口音、情緒指令都不得含「不…／別…／沒有…」這類否定句
assert negation_hits("語氣自然不刻意嘆氣") == ["不"] and negation_hits("不好意思地承認，語氣明朗親切、起音俐落平順") == []
assert negation_hits("音高不拔尖") and negation_hits("避免嘆氣") and negation_hits("沒有笑聲") and negation_hits("別拖長")
assert negation_hits("特別有精神") == [] and negation_hits("不耐煩的少年語氣") == []


def _walk_strings(o, path=""):
    if isinstance(o, str):
        yield path, o
    elif isinstance(o, dict):
        for k, v in o.items():
            if k.startswith("_note") or k in ("banned_words", "text", "must_have_phrases"):
                continue
            yield from _walk_strings(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _walk_strings(v, f"{path}[{i}]")


for path, txt in _walk_strings(cfg):
    assert not negation_hits(txt), ("voices_r3.json 含否定句", path, txt)
    assert not banned_hits(txt, cfg["banned_words"]), ("voices_r3.json 含禁用字眼", path, txt)
for v in cfg["voices"]:  # 第四輪：每個聲音都有錨點與門檻，錨點檔存在且 < 200KB
    ap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "anchors", v["anchor"])
    assert os.path.exists(ap) and os.path.getsize(ap) < 200_000, ap
    assert 0.5 < v["anchor_sim_min"] < 0.9, v["id"]
sd = {v["id"]: v for v in cfg["voices"]}
assert sd["kuro_A"]["f0"] == [95, 255] and sd["npc_woman_A"]["f0"] == [150, 235] and sd["npc_boy_A"]["f0"] == [110, 225] and sd["hare_D"]["f0"] == [200, 335]
assert "偏低沉" in sd["kuro_A"]["design"] and "略帶沙啞" in sd["kuro_A"]["design"] and "base_r4" in sd["kuro_A"]["design_variants"]  # 第五輪：翔正式採用 lowvoice 描述，F0 不收
assert "學姊" in cfg["must_have_phrases"] and cfg["dot_style"] in ("dot", "點") and cfg["gates"]["tiny_chars"] == 1
assert "嘆氣" not in json.dumps(cfg["voices"], ensure_ascii=False) and "喘" not in json.dumps(cfg["voices"], ensure_ascii=False)

# ---- 無聲調拼音 CER（第四輪）
assert to_pinyin("部落格") == to_pinyin("布洛格") and to_pinyin("用得") == to_pinyin("用的") and to_pinyin("啦") != to_pinyin("了")
c, _, _ = cer_pinyin(prep_text("貓咪部落格最佳化"), "猫咪布洛格最佳化")
assert c == 0, c  # 部落格≡布洛格
assert cer_equiv(prep_text("貓咪部落格最佳化"), "猫咪布洛格最佳化")[0] > 0.2  # 字元 CER 會誤擋
c, _, _ = cer_pinyin(prep_text("圖片最佳化，用得真好。"), "图片最佳化用的真好")
assert c == 0, c  # 用得≡用的
# ---- 句尾「啦」可以聽成「了」（第五輪）：只有 ref 最後一個音節是 la（原文「啦」）、hyp 最後一個音節是 le 時不計錯，並記錄 tail_la_as_le
d = cer_detail(prep_text("別、別突然講這麼溫柔的話啦！"), "别别突然讲这么温柔的话了")
assert d["cer"] == 0 and d["tail_la_as_le"] is True, d
d = cer_detail(prep_text("別、別突然講這麼溫柔的話啦！"), "别别突然讲这么温柔的话啦")
assert d["cer"] == 0 and d["tail_la_as_le"] is False, d  # 念對了就不用旗標
d = cer_detail(prep_text("別、別突然講這麼溫柔的啦話！"), "别别突然讲这么温柔的了话")
assert abs(d["cer"] - 1 / 12) < 1e-6 and d["tail_la_as_le"] is False, d  # 句中的啦／了照樣擋
d = cer_detail(prep_text("別、別突然講這麼溫柔的話啦！"), "别别突然讲这么温柔的话了了")
assert d["cer"] > 0, d  # 末尾多出來的字不算「啦→了」
d = cer_detail(prep_text("你來了。"), "你来啦")
assert d["cer"] > 0 and d["tail_la_as_le"] is False  # 原文是「了」、轉寫「啦」：不放寬
d = cer_detail(prep_text("好拉。"), "好了")
assert d["cer"] > 0 and d["tail_la_as_le"] is False  # 原文不是「啦」（是「拉」）：不放寬
c = cer_detail(prep_text("別、別突然講這麼溫柔的啦話！"), "别别突然讲这么温柔的了话")["cer"]
assert gate(dict(lang_top="zh", yue_prob=0.0, sv_lang="zh", sv_event="Speech", cer=c, asr_text="", f0_median_hz=250, duration_s=3.0, lead_s=0.3, tail_ratio=0.2, _hyp_norm=""), cfg["gates"], sd["rin_A"], 12)[1] == ["cer"]
c, _, _ = cer_pinyin(prep_text("結論先說！"), "杰伦先说")
assert c == 0, c  # 白名單（杰倫→結論）在拼音比對下本來就等價；白名單仍保留
c, ap, _ = cer_pinyin(prep_text("結論先說！"), "杰乐先说")
assert c == 0 and ap, (c, ap)  # 「杰乐」（le）不同音，靠白名單才放行
c, _, _ = cer_pinyin(prep_text("結論先說！"), "别论先说")
assert c > 0.2, c  # 真的念歪仍會被擋
c, _, _ = cer_pinyin(prep_text("今天天氣很好"), "杰伦先说")
assert c > 0.5
c, _, _ = cer_pinyin(prep_text("我決定了！全擋！Disallow 到底！"), "我决定了全挡第四捞到底")
assert c == 0, c  # 英文詞處照舊切段比對（英文詞被轉成中文亂字，不算錯）
c, _, _ = cer_pinyin(prep_text("我決定了！全擋！Disallow 到底！"), "我决定了全打第四捞到底")
assert abs(c - 1 / 8) < 1e-6, c  # 上一輪的 Disallow 案例：「擋→打」仍是 1 個錯
c, _, _ = cer_pinyin(prep_text("……貓咪部落格那套圖片最佳化與 LCP，用得真好。滿分。"), "猫咪布洛格那套图片最佳化与LCP用的真好满分")
assert c == 0, c  # 上一輪的 LCP 案例：部落格≡布洛格、用得≡用的、LCP 轉成拉丁字母
d = cer_detail(prep_text("……貓咪部落格那套圖片最佳化與 LCP，用得真好。滿分。"), "猫咪布洛格那套图片最佳化与LCP用的真好满分")
assert d["edge_errors"] == 0 and d["english_warn"] == [], d
# ---- 第五輪：含英文詞句子的拼音 CER 漏洞。各中文片段要依序對齊，英文詞前後不能多插字；縮寫／檔名在轉寫裡找不到對應要 english_warn
faq = prep_text("做 FAQ 的價值，是內容結構清楚，方便回答。")
d = cer_detail(faq, "作为f一q的价值是内容结构清楚方便回答")  # 千尋把「做 FAQ」念成「作為 F-一-Q」（上一輪 CER 0 通過）：「做」後面多了「為」
assert d["edge_errors"] == 1 and abs(d["cer"] - 1 / 15) < 1e-6, d
assert gate(dict(lang_top="zh", yue_prob=0.0, sv_lang="zh", sv_event="Speech", cer=d["cer"], cer_edge=d["edge_errors"], asr_text="", f0_median_hz=200, duration_s=5.0, lead_s=0.1, tail_ratio=0.2, _hyp_norm=""), cfg["gates"], sd["sensei_A"], 20)[1] == ["cer_edge"]
d = cer_detail(faq, "做faq的价值是内容结构清楚方便回答")
assert d["edge_errors"] == 0 and d["cer"] == 0 and d["english_warn"] == [], d
d = cer_detail(faq, "做f a q的价值是内容结构清楚方便回答")
assert d["edge_errors"] == 0 and d["cer"] == 0, d  # 字母逐個念出來也行
d = cer_detail(faq, "做的价值是内容结构清楚方便回答")
assert d["cer"] == 0 and d["english_warn"] and d["english_warn"][0]["token"] == "FAQ", d  # 縮寫整個沒念：不算錯，但進複核清單
d = cer_detail(faq, "做f一q的价值是内容结构清楚方便回答")
assert d["edge_errors"] == 0 and d["cer"] == 0, d  # 縮寫被聽成「F 一 Q」3 個單位 = 3 個字母，沒有超過額度；上面那句多了「為」才是 4 個單位
rob = prep_text("正確。另外，robots.txt 是請求，不是門鎖。")
d = cer_detail(rob, "正确另外珠宝TTXT是请求不是门锁")  # 上一輪 CER 0 通過的 robots.txt 念糊（Gemini：糊成「珠寶 TTXT」）
assert d["cer"] == 0 and d["english_warn"] and d["english_warn"][0]["heard"] == "珠宝TTXT", d
d = cer_detail(rob, "正确另外robots TXT是请求不是门锁")
assert d["cer"] == 0 and d["english_warn"] == [], d
d = cer_detail(prep_text("正確。另外，robots.txt 是請求，不是門鎖。", "點"), "正确另外robots点txt是请求不是门锁")
assert d["cer"] == 0 and d["english_warn"] == [], d  # 「點」變體：ref 的「點」是中文片段，要念對
d = cer_detail(prep_text("正確。另外，robots.txt 是請求，不是門鎖。", "點"), "正确另外robotstxt是请求不是门锁")
assert d["cer"] > 0, d  # 「點」沒念出來 = 1 個錯
# 各片段要依序：把兩個中文片段對調順序不能湊出 0
d = cer_detail(prep_text("先看 LCP 再看 CLS 最後收尾。"), "最后收尾LCP再看CLS先看")
assert d["cer"] > 0.5, d
# 首尾也不能任意多插字
d = cer_detail(prep_text("連月亮也 Disallow！"), "嗯连月亮也弟子")
assert d["cer"] > 0, d
d = cer_detail(prep_text("連月亮也 Disallow！"), "连月亮也了")  # 英文詞整個被念成一個字：不算錯，但「Disallow」不是縮寫／檔名，不進 english_warn
assert d["cer"] == 0 and d["english_warn"] == [], d
assert phrase_present("結論先說", norm_text("杰伦先说")) and not phrase_present("結論先說", norm_text("别论先说"))


def take(**kw):
    m = dict(lang_top="zh", yue_prob=0.0, sv_lang="zh", sv_event="Speech", cer=0.0, asr_text="", f0_median_hz=250, duration_s=3.0, lead_s=0.3, tail_ratio=0.2, _hyp_norm="")
    m.update(kw)
    return m


ok, f = gate(take(), G, V["rin_A"], 12)
assert ok, f
assert gate(take(sv_lang="yue"), G, V["rin_A"], 12)[1] == ["yue"]
assert gate(take(sv_lang="ja"), G, V["rin_A"], 12)[1] == ["sv_lang"]
assert gate(take(sv_lang=None), G, V["rin_A"], 12)[1] == ["sv_lang"]
assert gate(take(sv_event="Breath"), G, V["rin_A"], 12)[1] == ["sv_event"]
assert gate(take(cer=1 / 12), G, V["rin_A"], 12)[1] == ["cer"]  # ≤12 字：任何錯字都不行（1/12=0.083）
assert gate(take(cer=1 / 13), G, V["rin_A"], 13)[0]  # 13 字允許 1 個錯字
assert gate(take(cer=0.25), G, V["rin_A"], 4)[1] == ["cer"] and gate(take(cer=0.0), G, V["rin_A"], 4)[0]
assert gate(take(f0_median_hz=336), G, V["hare_D"], 12)[1] == ["f0_high"] and gate(take(f0_median_hz=330), G, V["hare_D"], 12)[0]
assert gate(take(f0_median_hz=256), G, V["kuro_A"], 12)[1] == ["f0_high"] and gate(take(f0_median_hz=250), G, V["kuro_A"], 12)[0]
assert gate(take(f0_median_hz=90), G, V["kuro_A"], 12)[1] == ["f0_low"] and gate(take(f0_median_hz=107), G, V["kuro_A"], 12)[0]  # 翔 [95, 255]（使用者選的錨點 107 Hz 要能過）
assert gate(take(f0_median_hz=226), G, V["npc_boy_A"], 12)[1] == ["f0_high"]
assert gate(take(f0_median_hz=105), G, V["npc_boy_A"], 12)[1] == ["f0_low"] and gate(take(f0_median_hz=111), G, V["npc_boy_A"], 12)[0]  # NPC 少年（籃球社隊長）[110, 225]
astro = dict(V["npc_boy_A"], f0=json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "produce", "speaker_map.json"), encoding="utf-8"))["npcs"]["天文社社長"]["f0"])
assert astro["f0"] == [125, 310] and gate(take(f0_median_hz=300), G, astro, 12)[0] and gate(take(f0_median_hz=311), G, astro, 12)[1] == ["f0_high"] and gate(take(f0_median_hz=120), G, astro, 12)[1] == ["f0_low"]  # 天文社社長 per-NPC 覆寫
assert gate(take(f0_median_hz=145), G, V["npc_woman_A"], 12)[1] == ["f0_low"] and gate(take(f0_median_hz=164), G, V["npc_woman_A"], 12)[0]  # 成年女性 [150, 235]（錨點 164 Hz 要能過）
assert gate(take(f0_median_hz=336), G, V["hare_D"], 12)[1] == ["f0_high"] and gate(take(f0_median_hz=318), G, V["hare_D"], 12)[0]  # 晴上限 335（錨點 318 Hz 要能過）
# ---- 說話人錨點守門：npc_woman_4 r0t1 與錨點的相似度 0.673（校準資料見 anchors/anchors.json）
assert gate(take(f0_median_hz=200, anchor_sim=0.673, lead_s=0.5), G, V["npc_woman_A"], 12)[1] == ["speaker"]
assert gate(take(f0_median_hz=200, anchor_sim=0.891, lead_s=0.5), G, V["npc_woman_A"], 12)[0]
assert gate(take(f0_median_hz=200, anchor_sim=None, lead_s=0.5), G, V["npc_woman_A"], 12)[0]  # 沒算相似度（沒有錨點）就不守這一關
assert gate(take(anchor_sim=0.01, duration_s=0.32), G, V["rin_A"], 4)[0]  # 短於 0.5 秒不守說話人（x-vector 不可靠）
assert gate(take(anchor_sim=0.30), G, V["rin_A"], 12)[1] == ["speaker"] and gate(take(anchor_sim=0.80), G, V["rin_A"], 12)[0]
# 第五輪：lead 只記錄、不擋（pyin 啟發式經實聽誤判率 100%：把 0 秒起音判成 1.3～3.5 秒）
assert gate(take(lead_s=3.5), G, V["rin_A"], 12)[0] and gate(take(lead_s=1.3, f0_median_hz=200), G, V["npc_woman_A"], 12)[0]
# 極短句（去標點 ≤ 1 字，「嗯。」「……我？」）跳過語種、F0、說話人守門；CER、雜訊事件仍守
assert tiny_line(len(norm_text(prep_text("嗯。"))), G) and tiny_line(len(norm_text(prep_text("……我？"))), G) and not tiny_line(len(norm_text(prep_text("好的。"))), G)
assert gate(take(sv_lang="en", f0_median_hz=60, anchor_sim=0.01, duration_s=0.32, cer=0.0), G, V["npc_boy_A"], 1)[0]
assert gate(take(sv_lang="en", f0_median_hz=60, anchor_sim=0.01, duration_s=0.32, cer=0.0), G, V["npc_boy_A"], 2)[1] == ["sv_lang", "f0_low"]
assert gate(take(cer=1.0, duration_s=0.32), G, V["npc_boy_A"], 1)[1] == ["cer"] and gate(take(sv_event="Cough", duration_s=0.32), G, V["npc_boy_A"], 1)[1] == ["sv_event"]
ok, f = gate(take(asr_text="杰伦先说", _hyp_norm=norm_text("杰伦先说")), G, V["hare_D"], 4, catchphrase=True, must_have=["結論先說"])
assert ok, f
ok, f = gate(take(asr_text="别论先说", _hyp_norm=norm_text("别论先说")), G, V["hare_D"], 4, catchphrase=True, must_have=["結論先說"])
assert "phrase" in f, f
# ================================================================ 第六輪：文字前處理
from r3_common import ACRONYMS, expand_acronyms, strip_lead_interj, strip_lead_punct, syl_match

R6 = [
    # (原文, acro_style, 預期)
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", None, "SEO 评审白鹭凛讲评：索引与标题规范皆已达标。"),  # 沒指定樣式 = 不展開（舊行為）
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "space", "S E O 评审白鹭凛讲评：索引与标题规范皆已达标。"),
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "comma", "S、E、O 评审白鹭凛讲评：索引与标题规范皆已达标。"),
    ("依社團整併令，六週後的「搜尋祭」將評 SEO、AEO、GEO。未達標者，廢社。", "space", "依社团整并令，六周后的「搜寻祭」将评 S E O、A E O、G E O。未达标者，废社。"),
    ("依社團整併令，六週後的「搜尋祭」將評 SEO、AEO、GEO。未達標者，廢社。", "comma", "依社团整并令，六周后的「搜寻祭」将评 S、E、O，A、E、O，G、E、O。未达标者，废社。"),  # 並列縮寫之間改逗號，字母串才分得出邊界
    ("把網站想成餐廳：菜多久上桌，是 LCP；按服務鈴後有沒有人理你，是 INP。", "space", "把网站想成餐厅：菜多久上桌，是 L C P；按服务铃后有没有人理你，是 I N P。"),
    ("還有：照片一載入，文字就往下彈。那是 CLS。", "comma", "还有：照片一载入，文字就往下弹。那是 C、L、S。"),
    ("做 FAQ 的價值，是內容結構清楚。", "space", "做 F A Q 的价值，是内容结构清楚。"),
    ("AEO，是讓館員能直接翻到那一頁。", "comma", "A、E、O，是让馆员能直接翻到那一页。"),
    # 不展開的詞：常見詞、混合大小寫、連字號、其他縮寫保持原樣
    ("買來的一千條連結、AI 灌出的五百頁，都違反垃圾內容政策。", "space", "买来的一千条连结、AI 灌出的五百页，都违反垃圾内容政策。"),
    ("頁面標題、內文、頁尾、JSON-LD，全部要一致。", "comma", "页面标题、内文、页尾、JSON-LD，全部要一致。"),
    ("每張都是相機原圖，總共一百二十 MB。對，反向 DNS 與 IP 範圍。", "space", "每张都是相机原图，总共一百二十 MB。对，反向 DNS 与 IP 范围。"),
    ("來訪的有 GPTBot、OAI-SearchBot、PerplexityBot。GEOS 和 SEOs 不是縮寫。", "space", "来访的有 GPTBot、OAI-SearchBot、PerplexityBot。GEOS 和 SEOs 不是缩写。"),
    # www：沿用同一種分隔寫法
    ("像 http 與 https，或有沒有 www。", "space", "像 http 与 https，或有没有 W W W。"),
    ("像 http 與 https，或有沒有 www。", "comma", "像 http 与 https，或有没有 W、W、W。"),
    ("像 http 與 https，或有沒有 www。", None, "像 http 与 https，或有没有 www。"),
    # 連續驚嘆號歸一
    ("結論先說：這個不行！！快把「萬能流量包」丟進回收桶！", None, "结论先说：这个不行！快把「万能流量包」丢进回收桶！"),
    ("真的假的！！！好耶！", None, "真的假的！好耶！"),
    ("真的嗎？！", None, "真的吗？！"),  # ？！不是連續驚嘆號，不動
    # 省略號之後句首殘留的孤立標點
    ("……！笨蛋。這種話，要事先預告。", None, "笨蛋。这种话，要事先预告。"),
    ("！這、這是巡邏。檢查花圃……生態。", None, "这，这是巡逻。检查花圃，生态。"),
    ("……？你泡的？", None, "你泡的？"),
    ("……，好吧。", None, "好吧。"),
    ("……？", None, "？"),  # 整句只剩標點：不動
    ("「！好」他說。", None, "「好」他说。"),
]
for src, st, exp in R6:
    got = prep_text(src, "點", st)
    if got != exp:
        bad += 1
        print("FAIL R6", repr(src), st, "→", repr(got), "預期", repr(exp))
assert expand_acronyms("SEO", None) == "SEO" and expand_acronyms("seo SEO", "space") == "seo S E O" and set(ACRONYMS) == {"SEO", "AEO", "GEO", "LCP", "INP", "CLS", "FAQ"}
assert strip_lead_punct("！笨蛋") == "笨蛋" and strip_lead_punct("，、？好") == "好" and strip_lead_punct("好！") == "好！" and strip_lead_punct("！") == "！"
# 展開後的文字拿來當 CER 參考：字母串仍是一個英文槽，行為與不展開一致（SEO 轉寫成 ICU → english_warn，不算錯字）
for st in ("space", "comma"):
    ref = prep_text("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "點", st)
    d = cer_detail(ref, "seo评审白鹭凛讲评索引与标题规范皆已达标")
    assert d["cer"] == 0 and d["edge_errors"] == 0 and d["english_warn"] == [], (st, d)
    d = cer_detail(ref, "s e o评审白鹭凛讲评索引与标题规范皆已达标")
    assert d["cer"] == 0 and d["edge_errors"] == 0 and d["english_warn"] == [], (st, d)  # 逐字母念出來被轉成 S E O
    d = cer_detail(ref, "icu评审白鹭凛讲评索引与标题规范皆已达标")
    assert d["cer"] == 0 and d["english_warn"] and d["english_warn"][0]["token"] == "SEO" and d["english_warn"][0]["acronym"], (st, d)  # 實聽 ICU：仍會進複核
www = prep_text("像 http 與 https，或有沒有 www。", "點", "space")
d = cer_detail(www, "像http与https或有没有www")
assert d["cer"] == 0 and d["english_warn"] == [], d
d = cer_detail(www, "像http与https或有没有")
assert d["cer"] == 0 and d["english_warn"] and d["english_warn"][0]["token"] == "WWW", d  # 漏念 www：進複核清單

# ---- 「著」：t2s 保留、pypinyin 給 zhu，ASR 寫「着」(zhe)（第六輪：誤殺）
assert to_pinyin("著") == ["zhu"] and to_pinyin("着") == ["zhe"]
ref = prep_text("你看著我說。")
for hyp in ("你看着我说", "你看著我说", "你看着我说。"):
    assert cer_detail(ref, hyp)["cer"] == 0, hyp
assert cer_detail(ref, "你看只我说")["cer"] > 0 and cer_detail(ref, "你看那我说")["cer"] > 0  # 真的念錯仍會擋
for syl in ("zhe", "zhuo", "zhu", "zhao"):
    assert syl_match(("c", "zhu", "著"), syl) and syl_match(("c", "zhe", "着"), syl)
assert not syl_match(("c", "zhu", "著"), "zhi") and not syl_match(("c", "zhu", "注"), "zhe") and syl_match(("c", "zhu", "注"), "zhu")  # 只放寬「著／着」，別的字不放寬
assert cer_detail(prep_text("著名的作者，穿著制服，著急。"), "着名的作者穿着制服着急")["cer"] == 0
assert cer_detail(prep_text("注意看。"), "着意看")["cer"] > 0  # 「注」不放寬

# ---- 句首語氣詞（圖書館員「哎呀」改送「欸呀！」「呀！」「咦，」時，轉寫開頭的語氣詞不計入 CER）
body = prep_text("連校友會，也想照這份改呢。")
assert cer_detail(body, "哎呀连校友会也想照这份改呢")["cer"] > 0.1  # 預設嚴格：多出來的「哎呀」要被算錯
d = cer_detail(body, "哎呀连校友会也想照这份改呢", lead_ignore=True)
assert d["cer"] == 0 and d["lead_interj"] == "哎呀", d
assert cer_detail(body, "诶呀连校友会也想照这份改呢", lead_ignore=True)["cer"] == 0 and cer_detail(body, "连校友会也想照这份改呢", lead_ignore=True)["cer"] == 0
assert cer_detail(body, "哎呀哎呀哎呀连校友会也想照这份改呢", lead_ignore=True)["cer"] > 0  # 最多忽略 3 個字
assert cer_detail(body, "哎呀连校友会也想照这份改了", lead_ignore=True)["cer"] > 0  # 後半句念錯仍會擋
assert strip_lead_interj("哎呀你好", "你好") == ("你好", "哎呀") and strip_lead_interj("啊你好", "啊你好") == ("啊你好", "")  # 參考本身以該字開頭就不去
assert strip_lead_interj("你好", "你好") == ("你好", "")

# ---- TTS：依卡型決定精度、fp16 出 NaN 時退回 fp32、依 VRAM 決定 batch（用假 torch，不需要 GPU）
import types
import numpy as np
from r3_common import TTS, pick_batch, pick_dtype

def fake_torch(bf16):
    cuda = types.SimpleNamespace(is_bf16_supported=lambda including_emulation=True: bf16 and not including_emulation or bf16, empty_cache=lambda: None)
    return types.SimpleNamespace(cuda=cuda, bfloat16="bf16", float16="fp16", float32="fp32")

assert pick_dtype(fake_torch(True)) == "bf16" and pick_dtype(fake_torch(False)) == "fp16"
assert (pick_batch(15), pick_batch(9), pick_batch(5)) == (12, 8, 4)
calls = []
def loader(dt):
    calls.append(dt)
    return dt
def gen_fp16_nan(model, items, lang, seed):
    w = np.full(100, 0.1, dtype=np.float32)
    if model == "fp16":
        w[3] = np.nan
    return [(w, 24000) for _ in items]
t = TTS(loader=loader, torch_mod=fake_torch(False), gen=gen_fp16_nan)
outs = t.batch([{}, {}], "Chinese", 1)
assert calls == ["fp16", "fp32"] and t.fallback_fp32 and t.precision == "fp32" and np.isfinite(outs[0][0]).all(), (calls, t.precision)
t2 = TTS(loader=loader, torch_mod=fake_torch(True), gen=gen_fp16_nan)
assert t2.precision == "bf16"  # bf16 卡不走 fp16 退回路徑
# ================================================================ 第七輪：句首縮寫（lead_acro）與句首守門（head_check）
from r3_common import HEAD_GATE_TOKENS, LEAD_ACRO_STYLES, head_check, penalty, starts_with_acronym

assert LEAD_ACRO_STYLES == ("dash",) and HEAD_GATE_TOKENS == ("SEO",) and cfg["lead_acronym_style"] in LEAD_ACRO_STYLES
R7 = [
    # (原文, acro_style, lead_acro, 預期)
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "comma", "dash", "S-E-O 评审白鹭凛讲评：索引与标题规范皆已达标。"),
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "comma", None, "S、E、O 评审白鹭凛讲评：索引与标题规范皆已达标。"),  # 不指定 = 第六輪的行為
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", "space", "dash", "S-E-O 评审白鹭凛讲评：索引与标题规范皆已达标。"),
    ("SEO 評審白鷺凜講評：索引與標題規範皆已達標。", None, "dash", "S-E-O 评审白鹭凛讲评：索引与标题规范皆已达标。"),  # 沒有一般縮寫樣式，只有句首規則也能單獨用
    ("「SEO」是什麼？", "comma", "dash", "「S-E-O」是什么？"),  # 句首的引號不影響
    ("這是 SEO 與 AEO。", "comma", "dash", "这是 S、E、O 与 A、E、O。"),  # 不在句首 → 照一般樣式
    ("好。SEO 很重要。", "comma", "dash", "好。S、E、O 很重要。"),  # 第二句的句首不算（只處理整句開頭）
    ("AEO，是讓館員能直接翻到那一頁。", "comma", "dash", "A、E、O，是让馆员能直接翻到那一页。"),  # 只有 SEO 有實測證據，AEO 句首不改
    ("SEO、AEO、GEO 是三個詞。", "comma", "dash", "S-E-O，A、E、O，G、E、O 是三个词。"),  # 並列時只有第一個（句首）用連字號
    ("SEOUL 很大", "comma", "dash", "SEOUL 很大"),
    ("seo 評審", "comma", "dash", "seo 评审"),  # 小寫不是縮寫
    ("……SEO 評審", "comma", "dash", "S-E-O 评审"),  # 句首的省略號先被移除
]
for src, st, lead, exp in R7:
    got = prep_text(src, "點", st, lead)
    if got != exp:
        bad += 1
        print("FAIL R7", repr(src), st, lead, "→", repr(got), "預期", repr(exp))
try:
    prep_text("SEO 評審", "點", "comma", "prefix")
    bad += 1
    print("FAIL R7 未知的 lead_acro 應該丟例外")
except ValueError:
    pass
assert starts_with_acronym("SEO 評審") == "SEO" and starts_with_acronym("「AEO，是」") == "AEO" and starts_with_acronym("這是 SEO") is None and starts_with_acronym("SEOUL") is None and starts_with_acronym("AI 很大") is None
# head_check：SEO／S E O／S-E-O／seo 通過；四欧／思欧／四字欧／斯欧／CO／ICU／SU 擋；CEO 與句中的 SEO 不算
for hyp, want in [("SEO评审白鹭凛讲评", (True, "ok")), ("S E O 评审白鹭凛", (True, "ok")), ("S-E-O评审", (True, "ok")), ("seo评审", (True, "ok")), ("S，E，O，评审", (True, "ok")),
                  ("四欧评审白鹿领奖评", (False, "blocked")), ("思欧评审", (False, "blocked")), ("四字欧评审", (False, "blocked")), ("斯欧评审", (False, "blocked")), ("CO评审", (False, "blocked")), ("icu评审白鹿", (False, "blocked")), ("SU评审", (False, "blocked")),
                  ("CEO评审", (False, "miss")), ("评审SEO", (False, "miss")), ("", (False, "miss")), ("的SEO评审", (False, "miss")), ("四EO评审", (False, "miss")), ("艾斯伊欧评审", (False, "miss"))]:
    got = head_check(norm_text(hyp))
    if got != want:
        bad += 1
        print("FAIL head_check", repr(hyp), got, want)
# gate：head_token = SEO 時轉寫開頭必須是 SEO（其餘條件都過）；不給 head_token 就不檢查（舊行為）
ok, f = gate(take(asr_text="SEO评审白鹭凛", _hyp_norm=norm_text("SEO评审白鹭凛")), G, V["rin_A"], 21, head_token="SEO")
assert ok and f == [], f
for bad_hyp in ("四欧评审白鹿领奖评", "CEO评审白鹿领奖评", "ICU评审白鹿", "思欧评审"):
    ok, f = gate(take(asr_text=bad_hyp, _hyp_norm=norm_text(bad_hyp)), G, V["rin_A"], 21, head_token="SEO")
    assert not ok and f == ["head"], (bad_hyp, f)
    assert gate(take(asr_text=bad_hyp, _hyp_norm=norm_text(bad_hyp)), G, V["rin_A"], 21)[0], bad_hyp  # 沒有 head_token = 不檢查
assert penalty(take(), ["head"]) > 0
print("OK" if not bad else f"{bad} 個文字預處理案例失敗")
sys.exit(1 if bad else 0)

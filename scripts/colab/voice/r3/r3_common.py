"""第三輪共用函式庫（r3 重跑與量產 `produce/` 共用）：文字預處理 v3、評測器（SenseVoice 為必要守門）、守門 v3、批次生成。

在 Colab VM 上與 voices_r3.json、asr_equiv.json 放在同一個資料夾（/content）；
`prep_text`、`norm_text`、`cer_equiv`、`gate` 不依賴 GPU，本機也能跑（需 opencc-python-reimplemented），見 tests_r3_common.py。

和第二輪（r2/r2_common.py）的差異：
  * prep_text：妳→你；句中「……／——」→「，」、句末→「。」、句首移除；阿拉伯數字轉成中文念法。
  * 守門：SenseVoice 載入失敗就直接中止（不再默默退回只用 Whisper）；語種必須是 zh；事件標籤（Breath/Cough/…）視為雜訊淘汰。
  * CER 上限 0.08（≤12 字的句子等於「一個字都不能錯」）；≤4 字的短句與口頭禪 = 0；已知 ASR 偏見詞走白名單（asr_equiv.json）。
  * 句首前導用 ASR 首字時間戳判定（取不到才退回 pyin 啟發式）。
  * F0 區間、lead 上限依聲音設定（voices_r3.json）。
"""

import json
import os
import re
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))


def load_audio_16k(path):
    """任何 ffmpeg 讀得動的檔（mp3／wav）→ 16 kHz 單聲道 float32。錨點與本機校準用。"""
    import subprocess

    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_json(name):
    """先找同資料夾，再找 /content（VM 上上傳的位置）。"""
    for d in (HERE, "/content"):
        p = os.path.join(d, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
    raise FileNotFoundError(name)


# ---------------------------------------------------------------- 文字預處理
_cc = None


def t2s(s):
    """OpenCC t2s：只轉字形（網站→网站），不是 tw2sp，不換成大陸用語。"""
    global _cc
    if _cc is None:
        from opencc import OpenCC

        _cc = OpenCC("t2s")
    return _cc.convert(s)


_CN = "零一二三四五六七八九"


def _cardinal(n):
    if n < 10:
        return _CN[n]
    if n < 20:
        return "十" + (_CN[n - 10] if n > 10 else "")
    if n < 100:
        t, u = divmod(n, 10)
        return _CN[t] + "十" + (_CN[u] if u else "")
    return "".join(_CN[int(c)] for c in str(n))


def digits_to_cn(s):
    """阿拉伯數字 → 中文念法：1～2 位數用一般數字讀法（82→八十二、12→十二），3 位以上或 0 開頭逐字讀（1985→一九八五）。"""

    def rep(m):
        d = m.group(0)
        if len(d) >= 3 or d[0] == "0":
            return "".join(_CN[int(c)] for c in d)
        return _cardinal(int(d))

    return re.sub(r"\d+", rep, s)


_PAUSE_TOKEN = "…—"  # 省略號與破折號：句首移除、句中→「，」、句末→「。」
_SENT_END = "。！？!?；;"
_COMMA = "，、；：,;:"
_CLOSERS = "」』）)”’"


def pause_marks(s):
    """「……」「——」的處理：句首（含句號後）直接移除；句末改成「。」；後面緊跟標點或收尾引號的直接吃掉；其餘（句中）改成「，」。"""
    s = re.sub(r"…+|\.{3,}|⋯+", "…", s)
    s = re.sub(r"[—─]+", "—", s)
    out = []
    n = len(s)
    for i, ch in enumerate(s):
        if ch not in _PAUSE_TOKEN:
            out.append(ch)
            continue
        prev = next((c for c in reversed(out) if not c.isspace()), "")
        nxt = next((c for c in s[i + 1 :] if not c.isspace()), "")
        if prev == "" or prev in _SENT_END:
            continue  # 句首
        if nxt == "":
            out.append("。")  # 句末
        elif nxt in _SENT_END or nxt in _COMMA or nxt in _CLOSERS or nxt in _PAUSE_TOKEN:
            continue
        elif prev in _COMMA:
            continue
        else:
            out.append("，")
    return "".join(out)


# OpenCC t2s 不轉、但會讓 TTS 念錯或念不穩的字（第五輪）。姊：TTS 把「學姊」念成「學子」（姊本來有 zǐ 讀音，簡體語料裡幾乎只見「姐」），
# 而 pypinyin 也把「姊」轉成 zi，拼音 CER 抓不到——所以文字與比對用的參考文字都要先換成「姐」。牠：與「它」同音 tā，簡體語料裡只見「它」。
CHAR_MAP = {"妳": "你", "姊": "姐", "牠": "它", "祂": "他"}
_CHAR_RE = re.compile("|".join(CHAR_MAP))


def map_chars(s):
    return _CHAR_RE.sub(lambda m: CHAR_MAP[m.group(0)], s)


DOT_STYLES = {"dot": " dot ", "點": " 點 "}  # 英文檔名／網域（robots.txt、llms.txt、googlebot.com）字母之間的「.」怎麼念；預設值在 voices_r3.json 的 dot_style


def expand_dots(s, style="dot"):
    """字母與字母之間的「.」（robots.txt）展開成口語念法，否則 TTS 常把整串念糊。style 見 DOT_STYLES；None 不展開。"""
    if not style:
        return s
    return re.sub(r"(?<=[A-Za-z])\.(?=[A-Za-z])", DOT_STYLES[style], s)


# 句首的「哎呀」後面接「，／……／—」時，TTS 會把它拖成一長串嘆氣（圖書館員 7 句裡 3 句）→ 改送「哎呀！」（遊戲顯示的文字不變）
_HEY_RE = re.compile(r"(^[\s「『…—]*|[。！？!?]\s*)哎呀(?:\s*[，,]|\s*[…—⋯]+)")


def hey_fix(s):
    return _HEY_RE.sub(lambda m: m.group(1) + "哎呀！", s)


# ---- 第六輪：全大寫縮寫逐字母念、www、連續驚嘆號、句首殘留標點
# Gemini 實聽第五輪：SEO 念成 ICU／SU／S-A、AEO 念成「哎呦」／AU、INP 念成 IMP、www 漏念。TTS 把整串大寫縮寫當成一個英文字念，
# 所以把「要逐字母念」的縮寫展開成字母之間有分隔的形式。展開哪些詞是白名單（不是所有大寫詞）：AI、JSON、IP、DNS、MB 之類常見詞展開後反而念得不自然，保持原樣。
ACRONYMS = ("SEO", "AEO", "GEO", "LCP", "INP", "CLS", "FAQ")
ACRO_STYLES = {"space": " ", "comma": "、"}  # "S E O"（空白）或 "S、E、O"（頓號）；用 SEO／AEO 句的 ASR 結果選一種寫進 voices_r3.json 的 acronym_style
_ACRO_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(ACRONYMS) + r")(?![A-Za-z])")
_WWW_RE = re.compile(r"(?<![A-Za-z])[Ww]{3}(?![A-Za-z])")


# ---- 第七輪：句首縮寫
# 實測（festival 三句「SEO 評審白鷺凜講評：…」）：SEO 在**句首**時，不論送「SEO／S E O／S、E、O」都被念成「四歐／思歐／CO／CEO」（第六輪 21 個 take 的 ASR 開頭 0/21 是 SEO），
# 同樣的寫法放在句中卻念得對。第七輪比較 5 種送字方案（見 docs/voice-casting.md §14）：句首寫成「S-E-O」ASR 開頭念對 9/27（33%）、「S，E，O」3/27、「S. E. O.」0/18。
# 所以句首的縮寫改用連字號寫法（`LEAD_ACRO_STYLES`），並且對句首是 SEO 的句子加一道「ASR 開頭必須是 SEO」的守門（`head_check`）。
LEAD_ACRO_STYLES = ("dash",)  # voices_r3.json 的 lead_acronym_style；None = 不特別處理
HEAD_GATE_TOKENS = ("SEO",)  # 有實測證據的縮寫才改寫法、才加開頭守門（只實測過 SEO；AEO 句首第六輪已有通過的候選，GEO 的 ASR 辨識本來就不穩）
_LEAD_ACRO_RE = re.compile(r"^[\s「『（(“\"'…—]*(" + "|".join(ACRONYMS) + r")(?![A-Za-z])")


def starts_with_acronym(text, acronyms=None):
    """句首（略過開頭的引號／空白／標點）是不是白名單內的全大寫縮寫。回傳該縮寫或 None。"""
    m = (_LEAD_ACRO_RE if acronyms is None else re.compile(r"^[\s「『（(“\"'…—]*(" + "|".join(acronyms) + r")(?![A-Za-z])")).match(text)
    return m.group(1) if m else None


def expand_acronyms(s, style, lead_style=None):
    """白名單內的全大寫縮寫 → 字母之間加分隔（style 見 ACRO_STYLES）；www（不分大小寫）→ 同樣寫法的 W W W。style 為 None 不動。
    lead_style（第七輪）："dash" = 句首的 SEO（`HEAD_GATE_TOKENS`）寫成「S-E-O」（其餘縮寫仍照 style）；None = 句首與其他縮寫一樣。"""
    if lead_style and lead_style not in LEAD_ACRO_STYLES:
        raise ValueError(f"lead_style {lead_style!r} 不在 {LEAD_ACRO_STYLES}")
    if not style and not lead_style:
        return s
    if style and ACRO_STYLES[style] == "、":  # 並列縮寫（SEO、AEO、GEO）：縮寫之間原本的頓號改成逗號，否則 9 個字母連成一串分不出邊界
        s = re.sub(r"(?<![A-Za-z])((?:" + "|".join(ACRONYMS) + r"))、(?=(?:" + "|".join(ACRONYMS) + r")(?![A-Za-z]))", r"\1，", s)
    if lead_style == "dash":
        m = _LEAD_ACRO_RE.match(s)
        if m and m.group(1) in HEAD_GATE_TOKENS:
            s = s[: m.start(1)] + "-".join(m.group(1)) + s[m.end(1) :]
    if not style:
        return s
    sep = ACRO_STYLES[style]
    s = _ACRO_RE.sub(lambda m: sep.join(m.group(1)), s)
    return _WWW_RE.sub(lambda m: sep.join("WWW"), s)


# 開頭被聽成這些 = 念錯（「S、E、O」→「四歐」「思歐」「四字歐」，或 C-O／ICU／SU）。ASR 是簡體輸出，輸入要先 norm_text（簡體、無標點空白、大寫）。
BLOCKED_HEAD = re.compile(r"^(?:[四思斯死私]字?[欧噢哦偶]|CO|ICU|SU)")


def head_check(norm_hyp, token="SEO"):
    """句首縮寫守門：轉寫（已 norm_text）必須以 token 開頭（「S E O」「S-E-O」「seo」都算）；開頭是四欧／思欧／四字欧／斯欧／CO／ICU／SU 一律擋。回傳 (是否通過, 'ok'|'blocked'|'miss')。"""
    if BLOCKED_HEAD.match(norm_hyp):
        return False, "blocked"
    if norm_hyp.startswith(token):
        return True, "ok"
    return False, "miss"


_MULTI_EXCL_RE = re.compile(r"[！!]{2,}")
_LEAD_PUNCT_RE = re.compile(r"^([\s「『]*)[！!？?，、]+\s*")


def strip_lead_punct(s):
    """去掉省略號之後句首殘留的孤立標點：「……！笨蛋」→ pause_marks 後剩「！笨蛋」，句首的「！」會誘發 TTS 大喘氣。整句只剩標點時不動。"""
    t = _LEAD_PUNCT_RE.sub(r"\1", s)
    return t if re.search(r"[A-Za-z0-9一-鿿]", t) else s


def prep_text(s, dot_style="dot", acro_style=None, lead_acro=None):
    """送進 TTS 的台詞（遊戲顯示文字不變）：妳→你／姊→姐／牠→它 → 連續驚嘆號歸一（！！→！）→ 句首「哎呀，」→「哎呀！」 → 檔名網域的「.」→ dot（或 點） → 省略號／破折號 → 句首殘留標點移除
    → 結巴頓號→逗號 → 全大寫縮寫與 www 逐字母展開（acro_style：space／comma／None=不展開；lead_acro：第七輪，"dash" = 句首的縮寫寫成 S-E-O）→ 數字轉中文 → 去 CJK 之間的空白 → t2s。"""
    s = map_chars(s)
    s = _MULTI_EXCL_RE.sub("！", s)
    s = hey_fix(s)
    s = expand_dots(s, dot_style)
    s = pause_marks(s)
    s = strip_lead_punct(s.strip())
    s = re.sub(r"([^\s、，。！？…])、\1", r"\1，\1", s)  # 結巴「別、別」→「別，別」（要在縮寫展開之前：「S、E、O」不能被它改掉）
    s = expand_acronyms(s, acro_style, lead_acro)
    s = digits_to_cn(s)
    s = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿])", "", s)
    return t2s(s).strip()


def prep_instruct(s):
    return t2s(s)


def banned_hits(instruct, banned):
    """情緒指令中的禁用字眼（氣音／破音／極快／響亮…）。第四輪起不再放行「不…破音」這類否定用法：否定句也會讓模型去做那件事，一律改寫成正向描述。"""
    return [w for w in banned if w in instruct]


# 否定詞 lint（第四輪）：「不刻意嘆氣」「不結巴破音」這類否定句會誘發模型真的去做；描述一律寫成正向。
# 放行的是情緒／慣用詞本身（不好意思、不耐煩、不悅、不安、不滿、不服氣、不愛），不是對聲音的否定要求。
_NEG_IDIOMS = ("不好意思", "不耐煩", "不悅", "不安", "不滿", "不服氣", "不愛", "不同")
_NEG_RE = re.compile(r"不|沒有|避免|禁止|切勿|勿|別")


def negation_hits(text):
    """回傳句中的否定用法（排除慣用情緒詞）。空清單 = 乾淨。"""
    t = text
    for idiom in _NEG_IDIOMS:
        t = t.replace(idiom, "□" * len(idiom))
    t = t.replace("特別", "□□").replace("分別", "□□").replace("區別", "□□").replace("告別", "□□")
    return [m.group(0) for m in _NEG_RE.finditer(t)]


def build_instruct(design, accent, emotion):
    """聲音描述（基底）＋口音正向描述＋本句情緒。情緒只在這裡出現。"""
    return prep_instruct(f"{design}{accent or ''}\n本句的語氣與情緒：{emotion}")


# ---------------------------------------------------------------- CER 與白名單
_PUNCT = r"[\s，。！？、…—：；「」『』“”‘’（）()\-,.!?:;'\"~·《》〈〉\[\]]"


def norm_text(s):
    s = digits_to_cn(t2s(map_chars(s)))
    return re.sub(_PUNCT, "", s).upper()


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_EQUIV = None


def equiv_entries():
    """asr_equiv.json → [(canonical_norm, [variant_norm…])]，皆已 t2s／正規化。"""
    global _EQUIV
    if _EQUIV is None:
        cfg = load_json("asr_equiv.json")
        _EQUIV = [(norm_text(e["canonical"]), [norm_text(v) for v in e["variants"]]) for e in cfg["entries"]]
    return _EQUIV


def apply_equiv(ref_n, hyp_n):
    """已知 ASR 偏見白名單：只有當「參考文字含該正規詞」時，才把轉寫裡的白名單變體換回正規詞。回傳 (hyp, 被換掉的變體清單)。"""
    applied = []
    for canon, variants in equiv_entries():
        if canon and canon in ref_n:
            for v in sorted(variants, key=len, reverse=True):
                if v and v in hyp_n:
                    hyp_n = hyp_n.replace(v, canon)
                    applied.append(v)
    return hyp_n, applied


def _substring_errors(seg, text):
    """seg 在 text 中的最佳子字串編輯距離（Sellers：text 兩端免費）。"""
    prev = [0] * (len(text) + 1)
    for i, ca in enumerate(seg, 1):
        cur = [i]
        for j, cb in enumerate(text, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return min(prev)


def cer_equiv(ref, hyp):
    """(CER, 白名單替換清單, 正規化後的 hyp)。

    含拉丁字母的句子（SEO、FAQ、Disallow…）：TTS 會用英文念這些詞，Paraformer 常把它轉成中文亂字（Disallow→「第四捞」）。
    所以把參考文字在拉丁詞處切成中文片段，每個片段各自在 hyp 裡找最佳子字串對齊，錯字數加總 / 中文字數。
    """
    r, h = norm_text(ref), norm_text(hyp)
    h, applied = apply_equiv(r, h)
    if re.search(r"[A-Z]", r):
        segs = [x for x in re.split(r"[A-Z0-9]+", r) if x]
        total = sum(len(x) for x in segs)
        if not total:
            return 0.0, applied, h
        return sum(_substring_errors(x, h) for x in segs) / total, applied, h
    if not r:
        return 0.0, applied, h
    return edit_distance(r, h) / len(r), applied, h


# ---- 無聲調拼音 CER（第四輪）：Paraformer 會把同音字聽成別的字（部落格→布洛格、用得→用的），字元 CER 因此誤擋念對的句子。
# 守門改比「無聲調拼音」序列（pypinyin Style.NORMAL）；字元 CER 只留作參考紀錄。
# 啦 la／了 le 的拼音不同，所以仍會被擋——這是刻意的：Paraformer 與 SenseVoice 兩個模型都聽成「了」，無法排除真的念錯。
def to_pinyin(s):
    """已正規化（簡體、無標點）的字串 → 無聲調拼音音節清單；非中文字元逐字原樣保留。"""
    from pypinyin import Style, lazy_pinyin

    return lazy_pinyin(s, style=Style.NORMAL, errors=lambda x: list(x))


def _ref_items(ref):
    """已 prep_text 的參考文字 → 有序項目：("c", 音節, 字) 一個中文字一項；("l", 大寫字母, 是否全大寫縮寫) 一整串拉丁字母（標點、空白不打斷，與 norm_text 一致）一項。"""
    t = digits_to_cn(t2s(map_chars(ref)))
    items, seg, latin = [], "", ""
    latin_raw = ""

    def flush_seg():
        nonlocal seg
        if seg:
            for ch, syl in zip(seg, to_pinyin(seg)):
                items.append(("c", syl, ch))
            seg = ""

    def flush_latin():
        nonlocal latin, latin_raw
        if latin:
            letters = [c for c in latin_raw if c.isalpha()]
            acr = len(letters) >= 2 and all(c.isupper() for c in letters)
            items.append(("l", latin.upper(), acr))
        latin, latin_raw = "", ""

    for ch in t:
        if re.fullmatch(_PUNCT, ch):
            continue
        if re.fullmatch(r"[A-Za-z0-9]", ch):
            flush_seg()
            latin += ch
            latin_raw += ch
        elif "\u3400" <= ch <= "\u9fff":
            flush_latin()
            seg += ch
        # 其他符號（／、＋ 等）忽略
    flush_seg()
    flush_latin()
    return items


def _lcs(a, b):
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0]
        for j, cb in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ca == cb else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


# 「著」是多音字（zhe／zhuo／zhu／zhao），t2s 保留「著」、pypinyin 給 zhu，ASR 卻常寫成「着」（zhe）→ 誤殺（第六輪）。
# 參考文字是「著／着」時，轉寫的 zhe／zhuo／zhu／zhao 任一個都算對；其餘字照舊逐字比拼音。
ZHE_CHARS = "著着"
ZHE_SYLLABLES = frozenset({"zhe", "zhuo", "zhu", "zhao"})


def syl_match(item, hyp_syl):
    """參考項目 ("c", 音節, 字) 與轉寫的一個音節是否相符（多音字「著」放寬）。"""
    return item[1] == hyp_syl or (item[2] in ZHE_CHARS and hyp_syl in ZHE_SYLLABLES)


# 句首語氣詞：圖書館員「哎呀，」改送「欸呀！」「呀！」「咦，」時，ASR 會把它寫成哎呀／唉呀／诶呀…，參考文字（只含後半句）沒有它，
# 轉寫開頭最多 3 個語氣詞字元不計入 CER（只在 lead_ignore 時；「整個拿掉」的方案用嚴格比對，TTS 自己加出來的哎呀要被擋）
INTERJ_CHARS = "哎欸诶唉爱矮艾埃啊呀咦咿呃呵哦嗯"


def strip_lead_interj(hyp_n, ref_n="", max_chars=3):
    """hyp_n、ref_n 已 norm_text。回傳 (去掉句首語氣詞的 hyp, 被去掉的字串)。參考文字本身就以該字開頭時不去。"""
    k = 0
    while k < min(max_chars, len(hyp_n)) and hyp_n[k] in INTERJ_CHARS and not (k < len(ref_n) and ref_n[k] == hyp_n[k]):
        k += 1
    return hyp_n[k:], hyp_n[:k]


def _align(items, hyp):
    """有序全域對齊（第五輪）。中文字逐字比拼音（代換／漏字／多字各 1 個錯）；拉丁詞是一個「槽」，可吃掉 hyp 的任意 0～len(字母) 個單位而不算錯
    （Disallow→「第四捞」、FAQ→「F一Q」），超過額度的部分算錯，且是「英文邊界錯」。hyp 在槽的前後多插一個字（做 FAQ → 作為 F一Q 的「為」）同樣算邊界錯。
    回傳 (錯字數, 邊界錯數, 每個槽對到的 hyp 單位範圍 {項目索引: (起, 迄)})。比較順序：先錯字數、再邊界錯數。"""
    n, m = len(items), len(hyp)
    INF = (10**9, 10**9)
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    bp = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = (0, 0)

    def relax(i, j, cost, prev):
        if cost < dp[i][j]:
            dp[i][j], bp[i][j] = cost, prev

    def is_slot(k):
        return 0 <= k < n and items[k][0] == "l"

    for i in range(n + 1):
        for j in range(m + 1):
            cur = dp[i][j]
            if cur == INF:
                continue
            if j < m:  # hyp 多出一個單位：插入錯；緊貼拉丁槽（前一項或下一項是槽）算邊界錯
                edge = 1 if (is_slot(i) or is_slot(i - 1)) else 0
                relax(i, j + 1, (cur[0] + 1, cur[1] + edge), (i, j, "ins", 1))
            if i < n:
                it = items[i]
                if it[0] == "c":
                    if j < m:
                        relax(i + 1, j + 1, (cur[0] + (not syl_match(items[i], hyp[j])), cur[1]), (i, j, "sub", 1))
                    relax(i + 1, j, (cur[0] + 1, cur[1]), (i, j, "del", 0))
                else:
                    budget = len(it[1])
                    for g in range(0, m - j + 1):
                        ex = max(0, g - budget)
                        relax(i + 1, j + g, (cur[0] + ex, cur[1] + ex), (i, j, "slot", g))
    cost = dp[n][m]
    gaps, i, j = {}, n, m
    while (i, j) != (0, 0):
        pi, pj, op, g = bp[i][j]
        if op == "slot":
            gaps[pi] = (pj, pj + g)
        i, j = pi, pj
    return cost[0], cost[1], gaps


def cer_detail(ref, hyp, lead_ignore=False):
    """第五輪的拼音 CER 與英文檢查。ref 一律是 prep_text 之後送進 TTS 的文字（第六輪：句首語氣詞改送方案時是「去掉語氣詞的後半句」，並傳 lead_ignore=True，見 strip_lead_interj）。回傳 dict：
    cer（錯字數 / 參考中文字數）、edge_errors（英文詞前後的邊界錯：中文片段與英文槽之間多出的字，必須為 0）、
    english_warn（[{"token","heard"}]：全大寫縮寫或檔名／網域在轉寫裡找不到對應——轉寫裡與它共有的字母不到一半，例如 robots.txt 被念成「珠寶 TTXT」；只進人工複核，不擋）、
    tail_la_as_le（參考最後一個字是「啦」、轉寫最後一個音節是 le：TTS 常把句尾的啦弱化成輕聲的了，視為可接受，不計錯，但記錄供複核）、applied（白名單換算）、hyp_n。"""
    r = norm_text(ref)
    h, applied = apply_equiv(r, norm_text(hyp))
    interj = ""
    if lead_ignore:
        h, interj = strip_lead_interj(h, r)
    hp = to_pinyin(h)
    items = _ref_items(ref)
    cjk = [it for it in items if it[0] == "c"]
    tail = False
    if cjk and items[-1][0] == "c" and items[-1][2] == "啦" and items[-1][1] == "la" and hp and hp[-1] == "le":
        hp = hp[:-1] + ["la"]
        tail = True
    errs, edge, gaps = _align(items, hp)
    warn = []
    for k, it in enumerate(items):
        if it[0] != "l":
            continue
        # 只有「全大寫縮寫」與「檔名／網域」（robots.txt→robots dot txt，或 robots 點 txt）才進複核清單：一般英文單字（Disallow）ASR 幾乎一律轉成中文亂字，警告沒有資訊量
        file_like = "DOT" in it[1][1:-1] or (k > 0 and items[k - 1][0] == "c" and items[k - 1][2] == "點") or (k + 1 < len(items) and items[k + 1][0] == "c" and items[k + 1][2] == "點")
        if not (it[2] or file_like):
            continue
        a, b = gaps.get(k, (0, 0))
        gap = hp[a:b]
        letters = "".join(c for c in gap if len(c) == 1 and c.isascii() and c.isalpha()).upper()
        if _lcs(it[1], letters) * 2 < len(it[1]):
            warn.append({"token": it[1], "acronym": it[2], "heard": h[a:b] if len(h) == len(hp) else "".join(gap)})
    total = len(cjk)
    return {"cer": (errs / total) if total else 0.0, "edge_errors": edge, "english_warn": warn, "tail_la_as_le": tail, "applied": applied, "hyp_n": h, "lead_interj": interj}


def cer_pinyin(ref, hyp):
    """(無聲調拼音 CER, 白名單替換清單, 正規化後的 hyp)。第五輪起是有序全域對齊（見 _align／cer_detail），英文詞前後不能多插字。"""
    d = cer_detail(ref, hyp)
    return d["cer"], d["applied"], d["hyp_n"]


def phrase_present(phrase, hyp_n):
    """必須出現的口頭禪是否在轉寫裡：字面包含，或無聲調拼音序列包含（杰伦先说≡结论先说）。hyp_n 已正規化。"""
    p = norm_text(phrase)
    if p in hyp_n:
        return True
    pp, hp = to_pinyin(p), to_pinyin(hyp_n)
    return any(hp[i : i + len(pp)] == pp for i in range(len(hp) - len(pp) + 1))


def cos(a, b):
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


# ---------------------------------------------------------------- 評測器
SV_EVENTS = {"BGM", "Speech", "Applause", "Laughter", "Cry", "Sneeze", "Breath", "Cough"}
SV_EMOTIONS = {"HAPPY", "SAD", "ANGRY", "NEUTRAL", "FEARFUL", "DISGUSTED", "SURPRISED"}
SV_LANGS = {"zh", "en", "yue", "ja", "ko", "nospeech"}


def _funasr_load(label, candidates):
    """依序嘗試 (kwargs, 說明)：先 Hugging Face（快），再 ModelScope（慢，第二輪實測下載約 16 分鐘）。"""
    from funasr import AutoModel

    last = None
    for kw, why in candidates:
        t0 = time.time()
        try:
            m = AutoModel(device="cuda:0", disable_update=True, **kw)
            log(f"{label} 載入完成（{why}，{time.time() - t0:.0f}s）")
            return m
        except Exception as e:  # noqa: BLE001
            last = e
            log(f"{label} 用 {why} 載入失敗（{type(e).__name__}: {str(e)[:100]}），換下一個")
    raise RuntimeError(f"{label} 所有來源都載入失敗：{last}")


class Evaluator:
    """Whisper-large-v3 語種偵測（含 yue）、Paraformer-zh 純普通話 ASR（含字級時間戳）、SenseVoiceSmall（語種／事件標籤，**必要**）、WavLM x-vector、yin/pyin 音高。"""

    def __init__(self, use_whisper=True):
        import torch
        from transformers import AutoFeatureExtractor, WavLMForXVector

        self.torch = torch
        self.wmodel = None
        if use_whisper:
            from transformers import WhisperForConditionalGeneration, WhisperProcessor

            log("載入 Whisper-large-v3（輔助語種偵測）…")
            self.wproc = WhisperProcessor.from_pretrained("openai/whisper-large-v3")
            self.wmodel = WhisperForConditionalGeneration.from_pretrained("openai/whisper-large-v3", torch_dtype=torch.float16).cuda().eval()
            lang_to_id = self.wmodel.generation_config.lang_to_id
            self.lang_codes = [k.strip("<|>") for k in lang_to_id]
            self.lang_ids = [lang_to_id[k] for k in lang_to_id]
            self.sot = self.wmodel.generation_config.decoder_start_token_id
            assert "yue" in self.lang_codes

        log("載入 Paraformer-zh（純普通話 ASR，要字級時間戳）…")
        self.asr = _funasr_load("Paraformer-zh", [({"model": "paraformer-zh", "hub": "hf"}, "HF funasr/paraformer-zh"), ({"model": "paraformer-zh"}, "ModelScope")])
        log("載入 SenseVoiceSmall（語種守門，必要）…")
        self.sv_lid = _funasr_load("SenseVoiceSmall", [({"model": "FunAudioLLM/SenseVoiceSmall", "hub": "hf"}, "HF FunAudioLLM/SenseVoiceSmall"), ({"model": "iic/SenseVoiceSmall"}, "ModelScope")])

        log("載入 WavLM x-vector …")
        self.fe = AutoFeatureExtractor.from_pretrained("microsoft/wavlm-base-plus-sv")
        self.sv = WavLMForXVector.from_pretrained("microsoft/wavlm-base-plus-sv").cuda().eval()
        self.anchors = {}

    @staticmethod
    def to16k(wav, sr):
        import librosa

        return librosa.resample(np.asarray(wav, dtype=np.float32), orig_sr=sr, target_sr=16000)

    def detect_language(self, w16):
        if self.wmodel is None:
            return {"top": None, "yue": 0.0, "zh": 0.0, "top4": {}}
        torch = self.torch
        with torch.no_grad():
            feats = self.wproc(w16[: 16000 * 30], sampling_rate=16000, return_tensors="pt").input_features.cuda().half()
            logits = self.wmodel(input_features=feats, decoder_input_ids=torch.tensor([[self.sot]]).cuda()).logits[0, -1].float()
            p = torch.softmax(logits[self.lang_ids], dim=-1).cpu().numpy()
        order = np.argsort(-p)
        return {"top": self.lang_codes[order[0]], "yue": float(p[self.lang_codes.index("yue")]), "zh": float(p[self.lang_codes.index("zh")]), "top4": {self.lang_codes[i]: round(float(p[i]), 3) for i in order[:4]}}

    def transcribe(self, w16):
        """回傳 (轉寫, 第一個字的起點秒數或 None, 時間戳筆數)。"""
        try:
            res = self.asr.generate(input=w16[: 16000 * 30].astype(np.float32), batch_size_s=60)
            if not res:
                return "", None, 0
            ts = res[0].get("timestamp") or []
            first = float(ts[0][0]) / 1000.0 if ts else None
            return (res[0].get("text") or "").strip(), first, len(ts)
        except Exception as e:  # noqa: BLE001
            log(f"ASR 失敗：{type(e).__name__}: {str(e)[:120]}")
            return "", None, 0

    def sense_voice(self, w16):
        """SenseVoice：(語種, 事件, 情緒標籤, 轉寫)。語種標籤解析不到回傳 None（守門視為失敗）。"""
        try:
            res = self.sv_lid.generate(input=w16[: 16000 * 30].astype(np.float32), language="auto", use_itn=True)
            raw = res[0]["text"] if res else ""
        except Exception as e:  # noqa: BLE001
            log(f"SenseVoice 失敗：{type(e).__name__}: {str(e)[:100]}")
            return None, None, None, ""
        tags = re.findall(r"<\|([^|]*)\|>", raw)
        lang = next((t for t in tags if t in SV_LANGS), None)
        event = next((t for t in tags if t in SV_EVENTS), None)
        emo = next((t for t in tags if t in SV_EMOTIONS), None)
        return lang, event, emo, re.sub(r"<\|[^|]*\|>", "", raw)

    def load_anchors(self, voices, anchor_dir):
        """每個聲音一個參考錨點音檔（mp3，`anchors/<voice_id>.mp3`）→ 說話人嵌入。voices 裡有 `anchor` 欄位的都必須載得到，否則直接中止。"""
        self.anchors = {}
        for v in voices:
            if not v.get("anchor"):
                continue
            path = os.path.join(anchor_dir, v["anchor"])
            if not os.path.exists(path):
                raise FileNotFoundError(f"聲音 {v['id']} 的錨點 {path} 不存在")
            self.anchors[v["id"]] = self.embed(load_audio_16k(path))
        log(f"錨點載入：{sorted(self.anchors)}")

    def anchor_sim(self, voice_id, emb):
        a = self.anchors.get(voice_id)
        return None if a is None else round(cos(a, emb), 4)

    def embed(self, w16):
        torch = self.torch
        w16 = np.asarray(w16, dtype=np.float32)
        if len(w16) < 16000:  # WavLM x-vector 的 TDNN 輸入太短會直接丟例外（第四輪驗證：「嗯。」0.32 秒）→ 重複鋪滿到 1 秒再算
            w16 = np.tile(w16, int(np.ceil(16000 / max(1, len(w16)))))[:16000]
        with torch.no_grad():
            inp = self.fe(w16, sampling_rate=16000, return_tensors="pt", padding=True)
            e = self.sv(**{k: v.cuda() for k, v in inp.items()}).embeddings[0]
            return torch.nn.functional.normalize(e, dim=-1).cpu().numpy()

    @staticmethod
    def pitch_and_shape(w16):
        """yin F0 中位數（有能量的幀）、pyin 句首前導 lead_pyin、尾端能量比、第一個「有聲能量」起點 t_onset（rms > 2% 峰值）。"""
        import librosa

        hop = 256
        rms = librosa.feature.rms(y=w16, frame_length=1024, hop_length=hop)[0]
        yin = librosa.yin(w16, fmin=65, fmax=450, sr=16000, frame_length=2048, hop_length=hop)
        n = min(len(rms), len(yin))
        act = rms[:n] > 0.15 * np.max(rms)
        f0_med = float(np.median(yin[:n][act])) if act.sum() >= 3 else 0.0
        f0p, voiced, vprob = librosa.pyin(w16, fmin=65, fmax=450, sr=16000, frame_length=2048, hop_length=hop)
        ok = voiced & ~np.isnan(f0p) & (vprob > 0.5)
        n_voiced = int(ok.sum())

        def first_run(flags, k=3):
            run = 0
            for i, flag in enumerate(flags):
                run = run + 1 if flag else 0
                if run >= k:
                    return (i - k + 1) * hop / 16000
            return None

        t_energy = first_run(rms > 0.1 * np.max(rms))
        t_voiced = first_run(ok)
        t_onset = first_run(rms > 0.02 * np.max(rms))
        lead_pyin = (t_voiced - t_energy) if (t_voiced is not None and t_energy is not None and n_voiced >= 15) else None
        speech = rms[rms > 0.25 * np.max(rms)] if len(rms) else rms
        tail_ratio = float(np.mean(rms[-3:]) / (np.median(speech) + 1e-9)) if len(speech) else 0.0
        return {"f0": f0_med, "f0_pyin": float(np.median(f0p[ok])) if n_voiced >= 3 else 0.0, "voiced_frames": n_voiced, "lead_pyin": lead_pyin, "tail_ratio": tail_ratio, "t_onset": t_onset}

    def measure(self, wav, sr, ref_text, voice_id=None, lead_ignore=False):
        """一個 take 的完整機器指標。ref_text = 已 prep_text 的送進 TTS 的文字；voice_id 有錨點時另算 anchor_sim（與錨點音檔的說話人相似度）。
        lead_ignore：轉寫開頭的語氣詞（哎呀／欸呀…）不計入 CER（第六輪，見 strip_lead_interj）；`asr_text` 仍是原始轉寫。"""
        w16 = self.to16k(wav, sr)
        dur = len(wav) / sr
        lang = self.detect_language(w16)
        hyp, first_tok, n_ts = self.transcribe(w16)
        sv_lang, sv_event, sv_emo, sv_text = self.sense_voice(w16)
        shape = self.pitch_and_shape(w16)
        hyp_cmp = strip_lead_interj(norm_text(hyp), norm_text(ref_text))[0] if lead_ignore else hyp
        cer_char, applied, _ = cer_equiv(ref_text, hyp_cmp)
        cd = cer_detail(ref_text, hyp, lead_ignore=lead_ignore)
        cer = cd["cer"]
        emb = self.embed(w16)
        lead_asr = None
        if first_tok is not None and shape["t_onset"] is not None:
            lead_asr = max(0.0, first_tok - shape["t_onset"])
        lead = lead_asr if lead_asr is not None else shape["lead_pyin"]
        return {
            "duration_s": round(dur, 3),
            "chars_per_s": round(max(1, len(norm_text(ref_text))) / max(dur, 1e-3), 2),
            "asr_text": hyp,
            "cer": round(cer, 4),
            "cer_char": round(cer_char, 4),
            "cer_edge": cd["edge_errors"],
            "english_warn": cd["english_warn"],
            "lead_interj": cd["lead_interj"],
            "tail_la_as_le": cd["tail_la_as_le"],
            "equiv_applied": applied,
            "lang_top": lang["top"],
            "yue_prob": round(lang["yue"], 4),
            "zh_prob": round(lang["zh"], 4),
            "sv_lang": sv_lang,
            "sv_event": sv_event,
            "sv_emotion": sv_emo,
            "sv_text": sv_text,
            "f0_median_hz": round(shape["f0"], 1),
            "f0_pyin_hz": round(shape["f0_pyin"], 1),
            "voiced_frames": shape["voiced_frames"],
            "first_token_s": None if first_tok is None else round(first_tok, 3),
            "onset_s": None if shape["t_onset"] is None else round(shape["t_onset"], 3),
            "lead_asr_s": None if lead_asr is None else round(lead_asr, 2),
            "lead_pyin_s": None if shape["lead_pyin"] is None else round(shape["lead_pyin"], 2),
            "lead_s": None if lead is None else round(lead, 2),
            "tail_ratio": round(shape["tail_ratio"], 2),
            "anchor_sim": self.anchor_sim(voice_id, emb) if voice_id else None,
            "_hyp_norm": norm_text(hyp),
            "_emb": emb,
        }


# ---------------------------------------------------------------- 守門 v3
def dur_cap(gates, nchar):
    return gates["dur_cap"]["base_s"] + gates["dur_cap"]["per_char_s"] * nchar


def cer_limit(gates, nchar, catchphrase=False):
    return 0.0 if (catchphrase or nchar <= gates["short_chars"]) else gates["cer_max"]


def tiny_line(nchar, gates):
    """去掉標點後只有 1 個字以下（「嗯。」「……我？」）：語種、F0、說話人守門對 0.3 秒的音檔都不可靠（第四輪「嗯。」sv_lang／f0_low／speaker 全擋），一律跳過。"""
    return nchar <= gates.get("tiny_chars", 1)


def gate(m, gates, voice, nchar, catchphrase=False, must_have=(), head_token=None):
    """回傳 (通過, [失敗原因])。

    yue（Whisper 或 SenseVoice 判粵語）／sv_lang（SenseVoice 語種不是 zh，含解析失敗）／sv_event（Breath、Cough 等雜訊事件）／
    cer（無聲調拼音）／cer_edge（英文詞前後多插字，第五輪）／phrase（必須出現的口頭禪沒念對）／f0_none、f0_low、f0_high／long／tail／speaker（與錨點的說話人相似度太低）。
    **lead 只記錄、不擋**（第五輪：pyin 啟發式經實聽誤判率 100%，把 0 秒起音判成 1.3～3.5 秒；`lead_s` 照舊寫進 report）。
    極短句（去標點 ≤ 1 字）跳過語種、F0、說話人守門。
    head（第七輪）：head_token 不為 None（句首是 SEO 的句子）時，轉寫開頭必須是該縮寫（`head_check`），開頭被聽成四欧／思欧／CO／ICU／SU 的一律擋。
    """
    fails = []
    tiny = tiny_line(nchar, gates)
    if not tiny:
        if m["lang_top"] == "yue" or m["yue_prob"] > gates["yue_prob_max"] or m.get("sv_lang") == "yue":
            fails.append("yue")
        elif m.get("sv_lang") not in gates["sv_lang_ok"]:
            fails.append("sv_lang")
    if m.get("sv_event") in gates["sv_event_reject"]:
        fails.append("sv_event")
    if m["cer"] > cer_limit(gates, nchar, catchphrase):
        fails.append("cer")
    if m.get("cer_edge", 0) > 0:
        fails.append("cer_edge")
    if must_have:
        hyp_n = m.get("_hyp_norm") or norm_text(m["asr_text"])
        hyp_n, _ = apply_equiv(" ".join(norm_text(p) for p in must_have), hyp_n)
        if not all(phrase_present(p, hyp_n) for p in must_have):
            fails.append("phrase")
    if head_token:
        if not head_check(m.get("_hyp_norm") or norm_text(m["asr_text"]), head_token)[0]:
            fails.append("head")
    lo, hi = voice["f0"]
    if not tiny:
        if m["f0_median_hz"] <= 0:
            fails.append("f0_none")
        elif m["f0_median_hz"] < lo:
            fails.append("f0_low")
        elif m["f0_median_hz"] > hi:
            fails.append("f0_high")
    if m["duration_s"] > dur_cap(gates, nchar):
        fails.append("long")
    if m["tail_ratio"] > gates["tail_ratio_max"]:
        fails.append("tail")
    smin = voice.get("anchor_sim_min", gates.get("anchor_sim_min"))
    # 短於 0.5 秒的音檔（「嗯。」0.32 秒）x-vector 不可靠：驗證集實測相似度 0.01～0.46（同聲音的正常短句 0.83），所以不守這一關
    if not tiny and smin is not None and m.get("anchor_sim") is not None and m["duration_s"] >= gates.get("anchor_min_dur_s", 0.5) and m["anchor_sim"] < smin:
        fails.append("speaker")  # 說話人與該聲音的錨點不像（例如 npc_woman_4 的大叔嗓）
    return (not fails), fails


def penalty(m, fails):
    """失敗 take 的「有多糟」：用來在全部失敗時挑最接近通過的一個給人看。"""
    w = {"yue": 100, "sv_lang": 50, "sv_event": 5, "phrase": 20, "cer": 10, "f0_none": 20, "cer_edge": 10, "long": 30, "tail": 10, "speaker": 15, "lead": 0, "f0_low": 3, "f0_high": 3, "head": 12}
    return sum(w.get(f, 5) for f in fails) + m["cer"] * 10


# ---------------------------------------------------------------- 批次生成
GEN_KW = dict(do_sample=True, top_k=50, top_p=1.0, temperature=0.9, repetition_penalty=1.05)
TOK_PER_S = 12.5


def set_seed(s):
    import random

    import torch

    random.seed(s)
    np.random.seed(s)
    torch.manual_seed(s)
    torch.cuda.manual_seed_all(s)


def tok_budget(items):
    return int(max(it["cap"] for it in items) * TOK_PER_S) + 12


def design_batch(model, items, lang, seed):
    """一批（instruct, text）一起生成；OOM 折半重試。items: [{text_tts, instruct, cap}] → [(wav, sr)]。"""
    import torch

    set_seed(seed)
    try:
        wavs, sr = model.generate_voice_design(text=[it["text_tts"] for it in items], language=[lang] * len(items), instruct=[it["instruct"] for it in items], max_new_tokens=tok_budget(items), **GEN_KW)
        return [(np.asarray(w, dtype=np.float32), sr) for w in wavs]
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        if len(items) == 1:
            raise
        h = len(items) // 2
        return design_batch(model, items[:h], lang, seed) + design_batch(model, items[h:], lang, seed + 1)


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


# ---------------------------------------------------------------- 依卡型決定精度與批次（不寫死卡名）
def pick_dtype(torch_mod=None):
    """支援 bf16 的卡（A100／L4／H100…）用 bf16；不支援的（T4）用 fp16。包含模擬的 bf16 不算支援（T4 上模擬很慢）。"""
    torch = torch_mod
    if torch is None:
        import torch  # noqa: PLC0415
    try:
        ok = torch.cuda.is_bf16_supported(including_emulation=False)
    except TypeError:  # 舊版 torch 沒有這個參數
        ok = torch.cuda.is_bf16_supported()
    return torch.bfloat16 if ok else torch.float16


def pick_batch(free_gb, default=12):
    """依載入全部模型（TTS＋Whisper＋ASR＋WavLM）後剩餘的 VRAM 決定一批幾句。L4（24GB）剩 15GB 以上 → 12；T4（16GB）通常剩 6GB 上下 → 4。OOM 時 design_batch 仍會折半重試。"""
    return default if free_gb >= 12 else 8 if free_gb >= 8 else 4


def _bad_wav(w):
    w = np.asarray(w)
    return (not np.isfinite(w).all()) or float(np.max(np.abs(w))) == 0.0 or float(np.mean(np.abs(w) >= 0.999)) > 0.02


class TTS:
    """Qwen3-TTS VoiceDesign 的載入與批次生成。fp16 若出現 NaN／全零／大量削波（爆音），整批改用 fp32 重載重生，之後都用 fp32。"""

    NAME = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"

    def __init__(self, loader=None, torch_mod=None, gen=None):
        torch = torch_mod
        if torch is None:
            import torch  # noqa: PLC0415
        self.torch = torch
        self.loader = loader or self._default_loader
        self.gen = gen or design_batch
        self.dtype = pick_dtype(torch)
        self.fallback_fp32 = False
        log(f"TTS 精度：{self.dtype}（is_bf16_supported(including_emulation=False) 決定）")
        self.model = self.loader(self.dtype)

    def _default_loader(self, dtype):
        from qwen_tts import Qwen3TTSModel

        return Qwen3TTSModel.from_pretrained(self.NAME, device_map="cuda:0", dtype=dtype, attn_implementation="sdpa")

    @property
    def precision(self):
        return str(self.dtype).replace("torch.", "")

    def batch(self, items, lang, seed):
        outs = self.gen(self.model, items, lang, seed)
        if self.dtype == self.torch.float16 and any(_bad_wav(w) for w, _ in outs):
            log("fp16 出現 NaN／全零／削波 → 整批改用 fp32 重載重生，之後都用 fp32")
            del self.model
            try:
                self.torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass
            self.dtype = self.torch.float32
            self.fallback_fp32 = True
            self.model = self.loader(self.dtype)
            outs = self.gen(self.model, items, lang, seed)
        return outs

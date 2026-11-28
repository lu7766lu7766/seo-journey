"""第五輪試聽頁（單一 HTML 檔，所有 mp3 以 base64 內嵌，沒有任何相對路徑）。兩種模式：

  python3 build_page_r5.py r5 --work /tmp/seo-journey-audio/voice-r5/work --out /tmp/seo-journey-audio/voice-r5
      小驗證集（r5_ids.json）：依類別（姊／哎呀／robots.txt／FAQ／啦／翔）分組，列出通過版、失敗版、ASR 轉寫與「是否可繼續量產」的判定；
      dot／點 對照放在同一組。大小 < 5MB。
  python3 build_page_r5.py final --work /tmp/seo-journey-audio/voice-produce --public public/audio/voice --out /tmp/seo-journey-audio/voice-final [--seed 5]
      量產人工抽查頁：每個角色（rin、hare、mirai、sensei、kuro、4 位 NPC 名牌）隨機抽 8 句；加上全部 needs_review、english_warn、tail_la_as_le 的句子
      （review_flags.json）。needs_review 另附最接近的失敗版 ASR。

只用標準庫與 ffmpeg；r3_common 的 prep_text 用來顯示送進 TTS 的文字（需要 opencc）。
"""

import argparse
import base64
import html
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "r3"))
sys.path.insert(0, str(HERE.parent / "r2"))
from build_page_r2 import CSS  # noqa: E402
from r3_common import cer_detail, prep_text  # noqa: E402

E = lambda s: html.escape(str(s))  # noqa: E731
EXTRA_CSS = ".ver{border-left:4px solid var(--line);padding:4px 10px;margin:8px 0}.ver.ok{border-color:var(--ok)}.ver.fail{border-color:var(--warn)}.ver.bad{border-color:var(--acc)}.ver.pin{border-color:var(--acc2)}.tag{display:inline-block;font-size:12px;border:1px solid var(--acc2);color:var(--acc2);border-radius:99px;padding:0 8px;margin:0 4px 4px 0}.tag.w{border-color:var(--warn);color:var(--warn)}.verdict td.y{color:var(--ok)}.verdict td.n{color:var(--acc);font-weight:700}"


def b64(path):
    return "data:audio/mpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode("ascii")


def audio(path, keep=True):
    return f'<audio controls preload="metadata" src="{b64(path)}"></audio>' if keep else '<div class="meta">（為了控制頁面大小，這個音檔沒有內嵌）</div>'


def read(p):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def load_lines():
    return {f"{l['sceneId']}/{l['key']}": l for l in json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]}


def metrics_html(m, extra=""):
    return (f'<span class="gate">CER(拼音) {m.get("cer", 0):.3f}｜英文邊界錯 {m.get("cer_edge", 0)}｜F0 {m.get("f0_median_hz", 0):.0f} Hz｜說話人相似度 {m.get("anchor_sim")}｜起音（只記錄）{m.get("lead_s")}｜{m.get("duration_s", 0):.1f}s{extra}</span>'
            f'<div class="meta">ASR：{E(m.get("asr_text", ""))}</div>')


def flag_tags(m):
    t = ""
    for w in m.get("english_warn") or []:
        t += f'<span class="tag w">english_warn：{E(w["token"])} → 聽到「{E(w["heard"])}」</span>'
    if m.get("tail_la_as_le"):
        t += '<span class="tag w">tail_la_as_le：句尾「啦」聽成「了」（可接受）</span>'
    return t


class Budget:
    """所有內嵌音檔的總預算：超過就由優先序低（數字大）的開始不內嵌。"""

    def __init__(self, max_mb):
        self.limit = int(max_mb * 1e6 / 1.3334)
        self.items = []

    def add(self, path, prio):
        it = {"path": Path(path), "prio": prio, "size": Path(path).stat().st_size, "keep": True}
        self.items.append(it)
        return it

    def settle(self):
        total = sum(i["size"] for i in self.items)
        for it in sorted(self.items, key=lambda x: (-x["prio"], -x["size"])):
            if total <= self.limit:
                break
            if it["prio"] == 0:
                continue
            it["keep"] = False
            total -= it["size"]
        return total


def render(parts, budget):
    out = []
    for p in parts:
        out.append(p(budget) if callable(p) else p)
    return "".join(out)


# ------------------------------------------------------------------ r5 小驗證集
CATS = [
    ("姊", "含「姊」的句子（姊→姐 之後，TTS 不能再把「學姊」念成「學子」）", ["end-blackhat/d26e92f9e606", "end-hare/6b99d348ea91", "end-true/d3e07ca47215", "prologue/067246d77a82"]),
    ("哎呀", "圖書館員「哎呀」開頭（送「哎呀！」、輕快驚喜的情緒指令，不加 inner_pause）", ["sq-m1/076a06239f18", "sq-m1/c4dc84c8a3b7", "sq-m1/cb6530dfb4af", "sq-m1/97971c87a6ca", "sq-m1/9e97af91dfa1", "sq-m1/d9cbb0adbecc", "sq-m1/0795a06ff22c"]),
    ("英文檔名", "robots.txt／llms.txt／googlebot.com：「dot」與「點」兩種念法對照（每句各一版）", ["sq-m2/56a1ad0d4bd4", "sq-m3/bdaf9a2a3b4e", "sq-m2/a9d296b196c6"]),
    ("FAQ", "「做 FAQ 的價值」（上一輪被念成「作為 F-一-Q」）", ["sq-h3/74f108eb2500"]),
    ("啦", "晴句尾「啦」", ["date-hare-2/faf5b6b172db", "sq-h1/880e62bd3428"]),
    ("翔", "翔（lowvoice 描述正式採用，F0 [95,255]）", ["end-blackhat/62a21f83deac", "w6/df285d5d5fad"]),
]


def build_r5(a):
    work, out = Path(a.work), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    lines = load_lines()
    cfg = json.loads((HERE.parent / "r3" / "voices_r3.json").read_text(encoding="utf-8"))
    V = {v["id"]: v for v in cfg["voices"]}
    smap = json.loads((HERE / "speaker_map.json").read_text(encoding="utf-8"))
    stats = read(work / "mp3_stats.json") or {}
    fin = read(work / "finalize_summary.json") or {}
    budget = Budget(a.max_mb)
    results = {}  # id@tag → dict
    verdict = []
    blocks = []

    def find(lid, tag):
        scene, key = lid.split("/")
        sc = f"{scene}@{tag}" if tag else scene
        side = read(work / "raw" / "wav" / sc / f"{key}.json") or read(work / "raw" / "failed" / sc / f"{key}.json")
        rv = read(work / "raw" / "review" / sc / f"{key}.json") or {"kept": []}
        mp3 = work / "public-voice" / sc / f"{key}.mp3"
        return sc, key, side, rv, mp3

    def one(lid, tag, n):
        ln = lines[lid]
        sc, key, side, rv, mp3 = find(lid, tag)
        sp = ln["speaker"]
        vid = smap["speakers"][sp] if sp != "npc" else smap["npcs"][ln["name"]]["voice"]
        ok = bool(side and side["status"] == "done")
        takes = side["takes"] if side else []
        label = f"{lid}{'@' + tag if tag else ''}"
        r = {"id": label, "ok": ok, "attempts": len(takes), "voice": vid, "asr": side["metrics"]["asr_text"] if ok else None, "tts": side["text_tts"] if side else prep_text(ln["voiceText"])}
        results[label] = r
        who = ln.get("name") or sp
        tag_html = ('　<span class="emo">' + {"dot": "念 dot", "dian": "念 點"}[tag] + "</span>") if tag else ""
        h = (f'<div class="line" id="x{n}"><h4>{E(who)}（{E(vid)}）{tag_html}</h4>'
             f'<div class="txt">{E(ln["text"])}</div><div class="tts">送進 TTS：{E(r["tts"])}</div>')
        if ok:
            m = side["metrics"]
            au = budget.add(mp3, 0)
            st = stats.get(f"{lid}@{tag}" if tag else lid)
            h += (f'<div class="ver ok"><b>✅ 通過版</b>（第 {len(takes)} 個 take{"，收斂版" if side.get("softened") else ""}）{flag_tags(m)}'
                  f'{metrics_html(m, "｜成品 %s LUFS / %s dBTP" % (st["lufs"], st["true_peak_dbtp"]) if st else "")}@@A{id(au)}@@</div>')
            r["_au"] = au
        else:
            from collections import Counter
            rs = Counter(f for t in takes for f in t["fails"])
            h += f'<div class="ver bad"><b>⚠ {len(takes)} 個 take 全部失敗</b>：{E("、".join(f"{k}×{v}" for k, v in rs.most_common()))}</div>'
        fa = []
        for k, it in enumerate(rv.get("kept", []), 1):
            p = work / "raw" / "review" / sc / it["file"]
            if p.exists():
                au = budget.add(p, 1 + k)
                fa.append(au)
                h += (f'<div class="ver fail"><b>失敗版 f{k}</b>（{E("、".join(it["fails"]))}）<span class="gate">CER {it["cer"]:.3f}｜F0 {it["f0"]:.0f}｜{it["duration_s"]:.1f}s</span><div class="meta">ASR：{E(it["asr_text"])}</div>@@A{id(au)}@@</div>')
        h += "</div>"
        return h, r

    n = 0
    for cat, title, ids in CATS:
        body = ""
        for lid in ids:
            tags = [None]
            if cat == "英文檔名":
                tags = ["dot", "dian"]
            for tag in tags:
                n += 1
                h, r = one(lid, tag, n)
                body += h
                r["cat"] = cat
        blocks.append(f'<section class="char" id="{E(cat)}"><h3>{E(title)}</h3>{body}</section>')

    # ---- 判定
    def ok_cat(cat):
        rs = [r for r in results.values() if r["cat"] == cat]
        return sum(r["ok"] for r in rs), len(rs)

    rows = ""
    go = True
    for cat, title, _ in CATS:
        p, t = ok_cat(cat)
        passed = p >= 1
        go &= passed
        rows += f'<tr class="verdict"><td>{E(cat)}</td><td>{p}/{t}</td><td class="{"y" if passed else "n"}">{"✅ 至少 1 句通過" if passed else "❌ 沒有通過"}</td></tr>'
    # FAQ、姊：通過版的 ASR 轉寫必須正確。FAQ：沒有「作為」且拼音 CER／邊界錯為 0；姊：轉寫裡「學姐」的拼音（xue jie）在、沒有「學子」。
    # 沒有通過版的句子不擋（類別只要求至少 1 句通過），但列出來並附最接近的失敗版轉寫，讓人看是不是還念成「學子」。
    from r3_common import norm_text, to_pinyin

    def has_xuejie(asr):
        hp = to_pinyin(norm_text(asr))
        return any(hp[i : i + 2] == ["xue", "jie"] for i in range(len(hp) - 1))

    chk = ""
    for lid in ["sq-h3/74f108eb2500", "end-blackhat/d26e92f9e606", "end-hare/6b99d348ea91", "end-true/d3e07ca47215", "prologue/067246d77a82"]:
        r = results[lid]
        if r["ok"]:
            asr = r["asr"]
            if lid == "sq-h3/74f108eb2500":
                d = cer_detail(r["tts"], asr)
                good = d["cer"] == 0 and d["edge_errors"] == 0 and "作为" not in asr
            else:
                good = has_xuejie(asr) and "学子" not in asr and "雪子" not in asr
            go &= good
            verdict_txt = "✅ 轉寫正確" if good else "❌ 轉寫不正確"
        else:
            _, _, side, rv, _ = find(lid, None)
            asr = " ／ ".join(k["asr_text"] for k in rv.get("kept", []))
            good = all(has_xuejie(k["asr_text"]) for k in rv.get("kept", []))
            verdict_txt = ("（沒有通過版；失敗版的轉寫裡「學姐」都念對，只是別的字沒過）" if good else "（沒有通過版；失敗版有念成「學子」）")
        chk += f'<tr class="verdict"><td>{E(lid)}</td><td>{E(lines[lid]["voiceText"])}</td><td>{E(asr)}</td><td class="{"y" if good else "n"}">{verdict_txt}</td></tr>'
    # dot vs 點
    dd = ""
    for lid in ("sq-m2/56a1ad0d4bd4", "sq-m3/bdaf9a2a3b4e", "sq-m2/a9d296b196c6"):
        a_, b_ = results[f"{lid}@dot"], results[f"{lid}@dian"]
        dd += f'<tr><td>{E(lid)}</td><td>{"✅" if a_["ok"] else "❌"} {a_["attempts"]} take｜{E(a_["asr"] or "—")}</td><td>{"✅" if b_["ok"] else "❌"} {b_["attempts"]} take｜{E(b_["asr"] or "—")}</td></tr>'
    total = budget.settle()
    body = "".join(blocks)
    for it in budget.items:
        body = body.replace(f"@@A{id(it)}@@", audio(it["path"], it["keep"]))
    summ = (f'<div class="sum"><h3>能不能繼續量產？</h3><p><b>{"✅ 可以：各類都至少有 1 句通過，FAQ 與姊的通過版轉寫正確" if go else "❌ 不符合條件，不要硬跑量產"}</b></p>'
            f'<table><tr><th>類別</th><th>通過</th><th>判定</th></tr>{rows}</table>'
            f'<h4>FAQ、姊：通過版的 ASR 轉寫（Paraformer）</h4><table><tr><th>id</th><th>台詞</th><th>ASR</th><th>判定</th></tr>{chk}</table>'
            f'<h4>dot ／ 點 對照（ASR 能不能辨識出來）</h4><table><tr><th>句子</th><th>念 dot</th><th>念「點」</th></tr>{dd}</table>'
            f'<p class="meta">GPU：{E(fin.get("gpu_name"))}／{E(fin.get("precision"))}／批次 {E(fin.get("batch"))}；成品響度 {E(fin.get("lufs_min"))}～{E(fin.get("lufs_max"))} LUFS，最高 true peak {E(fin.get("true_peak_max_dbtp"))} dBTP。</p></div>')
    page = (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>角色聲音小驗證 第五輪・直到你找到我</title><style>{CSS}{EXTRA_CSS}</style></head><body>'
            f'<header><h1>角色聲音小驗證（第五輪：量產前的最後一次檢查）</h1><p class="lead">單一檔案、音檔全部內嵌。每句有通過版與保留的失敗版；ASR 只能判斷「念對沒有」，音色、情緒、台灣腔請用耳朵判斷。</p>{summ}</header><main>{body}</main></body></html>')
    (out / "index.html").write_text(page, encoding="utf-8")
    size = (out / "index.html").stat().st_size
    rel = re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page)
    print(f"wrote {out / 'index.html'} {size / 1e6:.2f} MB；相對路徑殘留：{rel[:3] or '無'}；GO={go}")
    (out / "verdict.json").write_text(json.dumps({"go": go, "results": {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in results.items()}}, ensure_ascii=False, indent=1), encoding="utf-8")
    if size > 5_000_000 or rel:
        sys.exit("頁面超過 5MB 或有相對路徑")


# ------------------------------------------------------------------ 量產人工抽查頁
def build_final(a):
    work, pub, out = Path(a.work), Path(a.public), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    lines = load_lines()
    man = json.loads((pub / "manifest.json").read_text(encoding="utf-8"))
    flags = read(work / "review_flags.json") or {}
    fin = read(work / "finalize_summary.json") or {}
    stats = read(work / "mp3_stats.json") or {}
    rng = random.Random(a.seed)
    flagged = {}
    for kind in ("needs_review", "english_warn", "tail_la_as_le"):
        for x in flags.get(kind, []):
            flagged.setdefault(x["id"], []).append(kind)
    by_who = {}
    for lid, ln in lines.items():
        if lid in man:
            by_who.setdefault(ln.get("name") or ln["speaker"], []).append(lid)
    order = ["rin", "hare", "mirai", "sensei", "kuro", "料理社社長", "圖書館員", "籃球社隊長", "天文社社長"]
    sample = {w: sorted(rng.sample(by_who.get(w, []), min(a.per_role, len(by_who.get(w, []))))) for w in order}
    budget = Budget(a.max_mb)
    parts = []

    def card(lid, kinds, n):
        ln = lines[lid]
        sc, key = lid.split("/")
        side = read(work / "raw" / "wav" / sc / f"{key}.json")
        fside = read(work / "raw" / "failed" / sc / f"{key}.json")
        mp3 = pub / sc / f"{key}.mp3"
        au = budget.add(mp3, 0 if kinds else 1)
        who = ln.get("name") or ln["speaker"]
        h = f'<div class="line"><h4>{n}. {E(who)}　<span class="meta">{E(lid)}</span></h4><div class="txt">{E(ln["text"])}</div><div class="tts">送進 TTS：{E(prep_text(ln["voiceText"]))}</div>'
        h += "".join(f'<span class="tag w">{E(k)}</span>' for k in kinds)
        pin = next((x for x in flags.get("pinned", []) if x["id"] == lid), None)
        if pin:
            h += '<span class="tag">pin（人工指定版本）</span>'
        if side and side.get("status") == "done":
            m = side["metrics"]
            st = stats.get(lid)
            h += f'<div class="ver ok">{flag_tags(m)}{metrics_html(m, "｜成品 %s LUFS / %s dBTP" % (st["lufs"], st["true_peak_dbtp"]) if st else "")}@@A{id(au)}@@</div>'
        elif lid in {x["id"] for x in flags.get("needs_review", [])}:
            x = next(x for x in flags["needs_review"] if x["id"] == lid)
            h += f'<div class="ver bad"><b>needs_review</b>（{int(x.get("attempts") or 0)} 個 take 都沒通過；用最接近的失敗版：{E("、".join(x["fails"]))}；CER {x["cer"]:.3f}；F0 {x["f0"]:.0f}）<div class="meta">ASR：{E(x["asr"])}</div>@@A{id(au)}@@</div>'
        else:
            h += f'<div class="ver pin"><div class="meta">{"人工指定版本" if pin else ""}</div>@@A{id(au)}@@</div>'
        return h + "</div>", au

    shown = set()
    n = 0
    html_blocks = []
    cards = []
    for w in order:
        body = ""
        for lid in sample[w]:
            n += 1
            h, au = card(lid, flagged.get(lid, []), n)
            body += h
            shown.add(lid)
            cards.append((au, None))
        html_blocks.append(f'<section class="char" id="{E(w)}"><h3>{E(w)}：隨機抽 {len(sample[w])} 句（共 {len(by_who.get(w, []))} 句有語音）</h3>{body}</section>')
    rest = [lid for lid in flagged if lid not in shown]
    body = ""
    for lid in sorted(rest, key=lambda x: (order.index(lines[x].get("name") or lines[x]["speaker"]), x)):
        n += 1
        h, au = card(lid, flagged[lid], n)
        body += h
    cnt = {k: len(flags.get(k, [])) for k in ("needs_review", "english_warn", "tail_la_as_le")}
    html_blocks.append(f'<section class="char" id="flags"><h3>需要人工複核：needs_review {cnt["needs_review"]}、english_warn {cnt["english_warn"]}、tail_la_as_le {cnt["tail_la_as_le"]}（與上面抽樣重複的不再列）</h3>{body or "<p>沒有其他句子。</p>"}</section>')
    unv = flags.get("unvoiced", [])
    unv_rows = "".join(f'<tr><td>{E(x["id"])}</td><td>{E(x["who"])}</td><td>{E(x["text"])}</td><td>{E(x["reason"])}</td></tr>' for x in unv) or '<tr><td colspan="4">沒有</td></tr>'
    budget.settle()
    body = "".join(html_blocks)
    for it in budget.items:
        body = body.replace(f"@@A{id(it)}@@", audio(it["path"], it["keep"]))
    c = fin.get("counts", {})
    sp_rows = "".join(f'<tr><td>{E(w)}</td><td>{b["lines"]}</td><td>{b["passed"]}</td><td>{b["pinned"]}</td><td>{b["needs_review"]}</td><td>{b["unvoiced"]}</td><td>{b["pending"]}</td><td>{(b["passed"] + b["pinned"]) / max(1, b["lines"]) * 100:.1f}%</td></tr>' for w, b in (fin.get("by_speaker") or {}).items())
    summ = (f'<div class="sum"><h3>量產結果</h3><p>劇本 {fin.get("lines_in_script")} 句；有語音 {fin.get("lines_with_voice")} 句；通過 {c.get("passed")}、pin {c.get("pinned")}、needs_review {c.get("needs_review")}、未配音 {c.get("unvoiced")}、尚未處理 {c.get("pending")}。總大小 {fin.get("total_mb")} MB、{fin.get("total_duration_s")} 秒；響度 {fin.get("lufs_min")}～{fin.get("lufs_max")} LUFS，最高 TP {fin.get("true_peak_max_dbtp")} dBTP；key 驗證 {fin.get("keys_verified")}。</p>'
            f'<table><tr><th>角色</th><th>句數</th><th>通過</th><th>pin</th><th>needs_review</th><th>未配音</th><th>未處理</th><th>通過率（含 pin）</th></tr>{sp_rows}</table>'
            f'<h4>未配音的句子</h4><table><tr><th>id</th><th>角色</th><th>台詞</th><th>原因</th></tr>{unv_rows}</table></div>')
    page = (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>角色語音量產抽查 · 直到你找到我</title><style>{CSS}{EXTRA_CSS}</style></head><body>'
            f'<header><h1>角色語音量產人工抽查</h1><p class="lead">每個角色隨機抽 {a.per_role} 句（seed={a.seed}），加上全部 needs_review、english_warn、tail_la_as_le。單一檔案、音檔內嵌。守門只能擋明顯壞掉的，音色、情緒、台灣腔請用耳朵判斷。</p>{summ}</header><main>{body}</main></body></html>')
    (out / "index.html").write_text(page, encoding="utf-8")
    size = (out / "index.html").stat().st_size
    rel = re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page)
    dropped = sum(1 for i in budget.items if not i["keep"])
    print(f"wrote {out / 'index.html'} {size / 1e6:.2f} MB；音檔 {len(budget.items)} 個，未內嵌 {dropped} 個；相對路徑殘留：{rel[:3] or '無'}")
    if rel:
        sys.exit("頁面仍有相對路徑")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["r5", "final"])
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--per-role", type=int, default=8)
    ap.add_argument("--max-mb", type=float, default=None)
    a = ap.parse_args()
    if a.max_mb is None:
        a.max_mb = 4.8 if a.mode == "r5" else 24.0
    (build_r5 if a.mode == "r5" else build_final)(a)


if __name__ == "__main__":
    main()

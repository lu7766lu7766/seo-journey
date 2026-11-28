"""第六輪補抽試聽頁（單一 HTML 檔：所有 mp3 以 base64 內嵌、沒有任何相對路徑、< 6MB）。

每句一張卡：原文、送進 TTS 的文字（每個方案各一）、情緒指令（每個方案各一）、目前上線的版本（標「現行」，取自 public/audio/voice）、各候選（編號 cN、方案、ASR 轉寫、指標、旗標）。
每句可勾選要用哪一個（cN 或「保留現行」），頁面上方的按鈕會產生 picks.json（給 apply_picks.py 用）。

用法：python3 build_page_r6.py --cand /tmp/seo-journey-audio/voice-r6/cand --out /tmp/seo-journey-audio/voice-r6 [--public public/audio/voice] [--summary <out>/finalize_summary.json]
"""

import argparse
import base64
import html
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE.parent / "r2"))
from build_page_r2 import CSS  # noqa: E402

E = lambda s: html.escape(str(s))  # noqa: E731
MAX_BYTES = 6_000_000
KIND = {"acronym": "縮寫念錯", "www": "www 漏念", "pitch": "音高刺耳", "sigh": "嘆氣拖沓", "hey": "「哎呀」開頭"}
SCHEME = {"main": "主方案", "eiya": "「欸呀！」", "ya": "「呀！」", "drop": "拿掉「哎呀，」", "yi": "「咦，」"}
EXTRA_CSS = (".ver{border-left:4px solid var(--line);padding:4px 10px;margin:8px 0}.ver.ok{border-color:var(--ok)}.ver.cur{border-color:var(--acc2)}.ver.warn{border-color:var(--warn)}"
             ".tag{display:inline-block;font-size:12px;border:1px solid var(--acc2);color:var(--acc2);border-radius:99px;padding:0 8px;margin:0 4px 4px 0}.tag.w{border-color:var(--warn);color:var(--warn)}"
             ".pick{display:inline-block;margin:2px 10px 2px 0;font-weight:700}.sch{margin:10px 0 2px;font-weight:700}.emo{font-size:13px;color:var(--mute,#888);margin:2px 0}"
             "#out{width:100%;min-height:8em;font-family:monospace}.nav a{margin-right:10px;font-size:13px}")


def b64(path, kbps=None):
    path = Path(path)
    if kbps:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.mp3"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-ac", "1", "-c:a", "libmp3lame", "-b:a", f"{kbps}k", str(out)], check=True)
            return "data:audio/mpeg;base64," + base64.b64encode(out.read_bytes()).decode("ascii")
    return "data:audio/mpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def audio(path, kbps=None):
    return f'<audio controls preload="metadata" src="{b64(path, kbps)}"></audio>'


def build(a, kbps=None):
    cand, out, public = Path(a.cand), Path(a.out), Path(a.public)
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    summ = json.loads(Path(a.summary).read_text(encoding="utf-8")) if Path(a.summary).exists() else {}
    flags = json.loads(Path(a.flags).read_text(encoding="utf-8")) if Path(a.flags).exists() else {}
    cur_flag = {}
    for kind in ("needs_review", "english_warn", "tail_la_as_le"):
        for x in flags.get(kind, []):
            cur_flag.setdefault(x["id"], []).append((kind, x))
    cards, nav, n = [], [], 0
    for line in plan["lines"]:
        lid = line["id"]
        sc, key = lid.split("/")
        side_p = cand / sc / f"{key}.json"
        if not side_p.exists():
            print(f"（略過 {lid}：沒有候選）")
            continue
        n += 1
        side = json.loads(side_p.read_text(encoding="utf-8"))
        who = line["npc"] or line["speaker"]
        nav.append(f'<a href="#l{n}">{n}. {E(who)}</a>')
        h = f'<div class="line" id="l{n}"><h4>{n}. {E(who)}　<span class="meta">{E(lid)}</span> <span class="tag">{E(KIND[line["kind"]])}</span></h4><div class="txt">{E(line["text"])}</div>'
        h += f'<div class="meta">聲音 {E(line["voice"])}｜F0 上限 {line["f0"][1]} Hz｜時長上限 {line["dur_max"]} s（{"指定值" if line["kind"] == "sigh" else "同角色同字數中位數 × 1.6"}）</div>'
        # 現行
        cur = public / sc / f"{key}.mp3"
        cf = "".join(f'<span class="tag w">{E(k)}</span>' for k, _ in cur_flag.get(lid, []))
        asr = next((x.get("asr") for k, x in cur_flag.get(lid, []) if x.get("asr")), None)
        h += f'<div class="ver cur"><b>現行</b>（目前上線）｜{line["current_duration_s"]} s {cf}' + (f'<div class="meta">ASR：{E(asr)}</div>' if asr else "") + (audio(cur, kbps) if cur.exists() else '<div class="meta">（找不到現行音檔）</div>') + "</div>"
        # 各方案：送字與情緒指令
        by_scheme = {}
        for c in side["candidates"]:
            by_scheme.setdefault(c["scheme"], []).append(c)
        for sch in line["schemes"]:
            cs = by_scheme.get(sch["id"], [])
            tts_txt = cs[0]["text_tts"] if cs else sch["src"]
            emo = cs[0]["emotion"] if cs else sch["emotion"]
            h += f'<div class="sch">{E(SCHEME.get(sch["id"], sch["id"]))}　<span class="meta">候選 {sum(1 for c in cs if c["passed"])}/{sch["n_want"]}</span></div><div class="tts">送進 TTS：{E(tts_txt)}</div><div class="emo">情緒指令：{E(emo)}</div>'
            for c in cs:
                tags = ""
                if not c["passed"]:
                    tags += f'<span class="tag w">守門未過（補位）：{E("、".join(c["fails"]))}</span>'
                if c.get("style"):
                    tags += f'<span class="tag">縮寫樣式：{"S E O（空白）" if c["style"] == "space" else "S、E、O（頓號）"}</span>'
                if c.get("tier") == 2:
                    tags += '<span class="tag">第二階（音高偏低）指令</span>'
                for w in c.get("english_warn") or []:
                    tags += f'<span class="tag w">english_warn：{E(w["token"])} → 聽到「{E(w["heard"])}」</span>'
                if c.get("lead_interj"):
                    tags += f'<span class="tag">句首語氣詞（ASR）：{E(c["lead_interj"])}</span>'
                if not c.get("dur_ok", True):
                    tags += '<span class="tag w">成品時長超過上限</span>'
                h += (f'<div class="ver {"ok" if c["passed"] else "warn"}"><label class="pick"><input type="radio" name="p{n}" value="{c["cand"]}" data-id="{E(lid)}"> {c["cand"]}</label>{tags}'
                      f'<span class="gate">CER(拼音) {c["cer"]:.3f}｜英文邊界錯 {c.get("cer_edge")}｜F0 {c["f0_median_hz"]:.0f} Hz｜說話人相似度 {c.get("anchor_sim")}｜{c["duration_s"]:.2f}s／上限 {c["dur_max"]}｜{c["lufs"]} LUFS／{c["true_peak_dbtp"]} dBTP｜SenseVoice 情緒 {E(c.get("sv_emotion"))}</span>'
                      f'<div class="meta">ASR：{E(c["asr_text"])}</div>{audio(cand / sc / (key + "__" + c["cand"] + ".mp3"), kbps)}</div>')
        h += f'<div class="ver"><label class="pick"><input type="radio" name="p{n}" value="keep" data-id="{E(lid)}"> 保留現行</label></div></div>'
        cards.append(h)
    info = summ.get("style_info") or {}
    srows = "".join(f'<tr><td>{E("S E O（空白）" if s == "space" else "S、E、O（頓號）")}</td><td>{v["takes"]}</td><td>{v["heard"]}／{v["total"]}（{v["heard_rate"] * 100:.0f}%）</td><td>{v["passed"]}／{v["takes"]}（{v["pass_rate"] * 100:.0f}%）</td></tr>' for s, v in info.items())
    head = (f'<div class="sum"><h3>這一輪做了什麼</h3><p>Gemini 實聽第五輪的 147 檔後挑出 {len(plan["lines"])} 句要重抽。每句多生成幾個「通過守門」的候選（時長另受同角色同字數中位數 × 1.6 的上限；哎呀句每種送字方案 2 個）。'
            f'請用耳朵挑；每句選一個 cN 或「保留現行」，按下方「產生 picks.json」，存成檔後交給 <code>apply_picks.py</code>（這一輪沒有套用，現行檔案沒被動過）。</p>'
            f'<p>候選：通過守門 {summ.get("passed_total", "—")}／目標 {summ.get("want_total", "—")}（補位的失敗版 {summ.get("filler_total", "—")}）；{summ.get("takes", "—")} 個 take；GPU {E(summ.get("gpu") or summ.get("hardware"))}／{E(summ.get("precision"))}；'
            f'CU 實際用量 {E(summ.get("cu_used"))}。</p>'
            f'<h4>縮寫分隔樣式比較（SEO／AEO 句的 ASR；「聽到」= 轉寫裡有 SEO／AEO 字樣）→ 選用：{E("S E O（空白）" if summ.get("style") == "space" else "S、E、O（頓號）")}</h4>'
            f'<table><tr><th>樣式</th><th>take 數</th><th>ASR 聽到縮寫</th><th>通過守門</th></tr>{srows}</table>'
            f'<p class="meta">ASR 只能判斷「念對沒有」，音色、情緒、台灣腔與是否刺耳請用耳朵判斷。GEO 的 ASR 常誤寫成「集郵」，不納入樣式比較。</p></div>'
            f'<p><button id="gen">產生 picks.json</button> <button id="copy">複製</button></p><textarea id="out" readonly placeholder="勾選後按「產生 picks.json」"></textarea><div class="nav">{"".join(nav)}</div>')
    js = ("<script>document.getElementById('gen').onclick=function(){var o={};document.querySelectorAll('input[type=radio]:checked').forEach(function(r){o[r.dataset.id]=r.value});"
          "document.getElementById('out').value=JSON.stringify(o,null,1)};document.getElementById('copy').onclick=function(){var t=document.getElementById('out');t.select();document.execCommand('copy')};</script>")
    page = (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>第六輪補抽試聽 · 直到你找到我</title><style>{CSS}{EXTRA_CSS}</style></head><body>'
            f'<header><h1>第六輪補抽試聽</h1><p class="lead">單一檔案、音檔全部內嵌。每句的「現行」是目前上線的版本。</p>{head}</header><main>{"".join(cards)}</main>{js}</body></html>')
    return page


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cand", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--plan", default=str(HERE / "r6_plan.json"))
    ap.add_argument("--summary")
    ap.add_argument("--flags", default=str(HERE / "review_flags.json"))
    a = ap.parse_args()
    a.summary = a.summary or str(Path(a.out) / "finalize_summary.json")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    page, kbps = build(a), None
    for k in (32, 24):  # 超過 6MB：頁面內嵌的副本降到 32／24 kbps（只影響試聽頁，不影響 cand/ 與正式檔）
        if len(page.encode("utf-8")) <= MAX_BYTES:
            break
        kbps = k
        page = build(a, kbps)
    (out / "index.html").write_text(page, encoding="utf-8")
    size = (out / "index.html").stat().st_size
    rel = re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page)
    print(f"wrote {out / 'index.html'} {size / 1e6:.2f} MB（內嵌副本 {'原檔 48 kbps' if kbps is None else f'{kbps} kbps'}）；audio {page.count('<audio')} 個；相對路徑殘留：{rel[:3] or '無'}")
    if size > MAX_BYTES or rel:
        sys.exit("頁面超過 6MB 或有相對路徑")


if __name__ == "__main__":
    main()

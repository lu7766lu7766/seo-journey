"""第七輪試聽頁（單一 HTML 檔：所有 mp3 以 base64 內嵌、沒有任何相對路徑、< 6MB）：festival 三句凜的句首 SEO。

每句一張卡：原文、現行版（上線中）、3 個候選（方案、送進 TTS 的文字、ASR 轉寫、句首判定、指標）。
裁切方案（前綴「本次的，」／「嗯，」再裁切）另附「裁切前原檔」與一張波形圖：紅線 = 切點，灰底 = 靜音間隙，並寫出切點前後各留多少毫秒的靜音、被裁掉那段的 ASR（不可含字母）。
每句可勾選要用哪一個（cN 或「保留現行」），按「產生 picks.json」→ apply_picks.py --cand <cand 目錄>。

用法：python3 build_page_r7.py --cand /tmp/seo-journey-audio/voice-r7/cand --out /tmp/seo-journey-audio/voice-r7 [--public public/audio/voice] [--summary <out>/finalize_summary.json]
"""

import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "r2"))
from build_page_r2 import CSS  # noqa: E402
from build_page_r6 import EXTRA_CSS, MAX_BYTES, audio  # noqa: E402

E = lambda s: html.escape(str(s))  # noqa: E731
CSS7 = EXTRA_CSS + ".wave{width:100%;max-width:640px;height:64px;display:block;margin:4px 0}.cut{font-size:13px}.raw{margin-left:14px;border-left:2px dashed var(--line);padding-left:10px}"


def envelope(path, n=320):
    """mp3 → n 個點的包絡（0～1）與總長（秒）。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    w = np.abs(np.frombuffer(raw, dtype=np.float32))
    if len(w) == 0:
        return np.zeros(n), 0.0
    edges = np.linspace(0, len(w), n + 1).astype(int)
    env = np.array([w[a:b].max() if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])])
    return env / max(env.max(), 1e-9), len(w) / 8000.0


def wave_svg(raw_mp3, trim):
    """原檔波形：紅線 = 切點、灰底 = 靜音間隙。原檔 mp3 沒有去靜音，時間軸與 VM 端量到的切點一致。"""
    env, dur = envelope(raw_mp3)
    if dur <= 0 or not trim or not trim.get("ok"):
        return ""
    W, H = 640, 64
    pts = " ".join(f"{i * W / len(env):.1f},{H / 2 - v * (H / 2 - 2):.1f}" for i, v in enumerate(env))
    pts2 = " ".join(f"{i * W / len(env):.1f},{H / 2 + v * (H / 2 - 2):.1f}" for i, v in reversed(list(enumerate(env))))
    x = lambda t: min(W, max(0.0, t / dur * W))  # noqa: E731
    return (f'<svg class="wave" viewBox="0 0 {W} {H}" preserveAspectRatio="none" role="img" aria-label="原檔波形與切點"><rect x="{x(trim["gap_start_s"]):.1f}" y="0" width="{max(1.5, x(trim["gap_end_s"]) - x(trim["gap_start_s"])):.1f}" height="{H}" fill="#8884"/>'
            f'<polygon points="{pts} {pts2}" fill="#4a7"/><line x1="{x(trim["cut_s"]):.1f}" x2="{x(trim["cut_s"]):.1f}" y1="0" y2="{H}" stroke="#d33" stroke-width="2"/></svg>')


def build(a, kbps=None):
    cand, out, public = Path(a.cand), Path(a.out), Path(a.public)
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    summ = json.loads(Path(a.summary).read_text(encoding="utf-8")) if Path(a.summary).exists() else {}
    labels = {s["id"]: s["label"] for s in plan["lines"][0]["schemes"]}
    cards, nav = [], []
    for n, line in enumerate(plan["lines"], 1):
        lid = line["id"]
        sc, key = lid.split("/")
        side = json.loads((cand / sc / f"{key}.json").read_text(encoding="utf-8"))
        nav.append(f'<a href="#l{n}">{n}. {E(line["speaker"])}</a>')
        h = f'<div class="line" id="l{n}"><h4>{n}. 凜　<span class="meta">{E(lid)}</span> <span class="tag">句首 SEO 念錯</span></h4><div class="txt">{E(line["text"])}</div>'
        h += f'<div class="meta">聲音 {E(line["voice"])}｜F0 上限 {line["f0"][1]} Hz｜時長上限 {line["dur_max"]} s（同角色同字數中位數 × 1.6）｜情緒指令：{E(line["schemes"][0]["emotion"])}</div>'
        cur = public / sc / f"{key}.mp3"
        h += f'<div class="ver cur"><b>現行</b>（目前上線；句首念成「四歐／ICU」）｜{line["current_duration_s"]} s' + (audio(cur, kbps) if cur.exists() else '<div class="meta">（找不到現行音檔）</div>') + "</div>"
        for c in side["candidates"]:
            tags = f'<span class="tag">{E(c["scheme_label"])}</span>'
            if not c["passed"]:
                tags += f'<span class="tag w">其他守門未過（補位）：{E("、".join(c["fails"]))}</span>'
            tags += '<span class="tag">句首 ASR：SEO ✓</span>'
            tr = c.get("trim")
            h += (f'<div class="ver {"ok" if c["passed"] else "warn"}"><label class="pick"><input type="radio" name="p{n}" value="{c["cand"]}" data-id="{E(lid)}"> {c["cand"]}</label>{tags}'
                  f'<span class="gate">CER(拼音) {c["cer"]:.3f}｜英文邊界錯 {c.get("cer_edge")}｜F0 {c["f0_median_hz"]:.0f} Hz｜說話人相似度 {c.get("anchor_sim")}｜{c["duration_s"]:.2f}s／上限 {c["dur_max"]}｜{c["lufs"]} LUFS／{c["true_peak_dbtp"]} dBTP</span>'
                  f'<div class="tts">送進 TTS：{E(c["text_tts"])}</div><div class="meta">ASR：{E(c["asr_text"])}</div>{audio(cand / sc / (key + "__" + c["cand"] + ".mp3"), kbps)}')
            if tr and tr.get("ok") and c.get("raw_file"):
                h += (f'<div class="raw"><div class="cut"><b>裁切</b>：原檔 {c["raw_dur_s"]:.2f} s → 切點 {tr["cut_s"]:.3f} s｜靜音間隙 {tr["gap_start_s"]:.3f}～{tr["gap_end_s"]:.3f} s（{tr["gap_ms"]:.0f} ms，門檻 {tr["thr_db"]:.0f} dB）｜'
                      f'切點離前綴尾 {tr["margin_before_ms"]:.0f} ms、離 SEO 起音 {tr["margin_after_ms"]:.0f} ms｜被裁掉那段的 ASR：「{E(c.get("head_asr") or "")}」（不含字母 = 沒有切到 S）</div>'
                      f'{wave_svg(cand / c["raw_file"], tr)}<div class="meta">裁切前原檔（含前綴）：</div>{audio(cand / c["raw_file"], kbps)}</div>')
            h += "</div>"
        if not side["candidates"]:
            h += '<div class="ver warn">沒有候選（所有方案的句首 ASR 都沒過）。</div>'
        h += f'<div class="ver"><label class="pick"><input type="radio" name="p{n}" value="keep" data-id="{E(lid)}"> 保留現行</label></div></div>'
        cards.append(h)
    by = summ.get("by_scheme") or {}
    rows = "".join(f'<tr><td>{E(labels.get(s, s))}</td><td>{v["takes"]}</td><td>{v["head_ok"]}／{v["takes"]}（{v["head_ok_rate"] * 100:.0f}%）</td><td>{v["passed"]}／{v["takes"]}（{v["pass_rate"] * 100:.0f}%）</td><td>{v["head_blocked"]}</td><td>{v["head_miss"]}</td><td>{v["trim_fail"]}／{v["head_leak"]}</td><td>{v.get("errors", 0)}</td></tr>' for s, v in by.items())
    unevaluated = [labels.get(k, k) for k, v in by.items() if v.get("errors", 0) >= max(3, v["takes"])]
    note = (f'<p><b>未評估的方案：</b>{E("、".join(unevaluated))}——這些方案的 take 幾乎全部在評測前例外（裁切後的前綴段 ASR 漏傳取樣率，已修正並補了測試），預算用完前沒有機會重跑；'
            f'所以這頁沒有「前綴再裁切」的候選與裁切點。</p>') if unevaluated else ""
    head = (f'<div class="sum"><h3>這一輪做了什麼</h3><p>festival 三句凜的「SEO 評審白鷺凜講評：…」，SEO 在句首時不論送「SEO／S E O／S、E、O」都念成「四歐／思歐／CO」，放在句中卻念得對。這輪比較 5 種送字方案（每句每方案 3 個 take 起）；'
            f'<b>句首守門</b>：ASR 轉寫開頭必須是 SEO（S E O／SEO 皆可），「四欧／思欧／四字欧／CO／ICU／SU」一律擋。每句留 3 個最好的候選（同一方案最多 2 個）。這一輪<b>沒有套用</b>：<code>public/audio/voice</code> 沒被動過。</p>'
            f'{note}'
            f'<p>{summ.get("takes", "—")} 個 take；GPU {E(summ.get("gpu") or summ.get("hardware"))}／{E(summ.get("precision"))}；CU 實際用量 {E(summ.get("cu_used"))}。</p>'
            f'<h4>各方案的 ASR 成功率（以 take 計；「句首 ASR 通過」= 轉寫開頭是 SEO）</h4><table><tr><th>方案</th><th>take 數</th><th>句首 ASR 通過</th><th>全部守門通過</th><th>被擋（四欧等）</th><th>其他沒辨識到</th><th>裁切失敗／切到 S</th><th>評測例外（沒計入）</th></tr>{rows}</table>'
            f'<p class="meta">ASR 只能判斷「念對沒有」，音色、情緒、台灣腔、裁切處有沒有爆音或殘留請用耳朵判斷。</p></div>'
            f'<p><button id="gen">產生 picks.json</button> <button id="copy">複製</button></p><textarea id="out" readonly placeholder="勾選後按「產生 picks.json」"></textarea><div class="nav">{"".join(nav)}</div>')
    js = ("<script>document.getElementById('gen').onclick=function(){var o={};document.querySelectorAll('input[type=radio]:checked').forEach(function(r){o[r.dataset.id]=r.value});"
          "document.getElementById('out').value=JSON.stringify(o,null,1)};document.getElementById('copy').onclick=function(){var t=document.getElementById('out');t.select();document.execCommand('copy')};</script>")
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>第七輪句首 SEO 試聽 · 直到你找到我</title><style>{CSS}{CSS7}</style></head><body>'
            f'<header><h1>第七輪：句首 SEO 試聽</h1><p class="lead">單一檔案、音檔全部內嵌。每句的「現行」是目前上線的版本。</p>{head}</header><main>{"".join(cards)}</main>{js}</body></html>')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cand", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--plan", default=str(HERE / "r7_plan.json"))
    ap.add_argument("--summary")
    a = ap.parse_args()
    a.summary = a.summary or str(Path(a.out) / "finalize_summary.json")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    page, kbps = build(a), None
    for k in (32, 24):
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

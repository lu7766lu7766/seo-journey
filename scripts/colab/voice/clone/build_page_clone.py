"""複製模式試產的試聽頁（單一 HTML 檔：所有 mp3 以 base64 內嵌，沒有任何相對路徑——使用者的檢視器播不了相對路徑的音檔，這是硬性要求）。

結構：頁首＝做法、一致性總表（新 vs 舊）；每個角色一區，最上方是該角色的錨點（使用者選定的那段錄音，48 kbps 版＋逐字稿與來源），
下面每句一張卡：原文、為什麼挑這句、送進 TTS 的文字，然後「舊版成品（目前上線）」與新版 3 個候選並排，每個都標 CER（拼音）、F0、時長、各編碼器對錨點的相似度、守門結果、取樣溫度。
新版候選用量產的 postprocess_r4.to_mp3（去頭尾靜音、短句壓縮、−16.7 LUFS、48 kbps）轉檔，所以聽到的就是上線會用的格式；舊版是 public/audio/voice 的現成 mp3。

用法：python3 build_page_clone.py --work <work/clone_pilot> --out <voice-clone-pilot> --analysis <out>/analysis.json [--public public/audio/voice]
輸出：<out>/index_單檔版.html（頁面超過 15 MB 時自動把內嵌副本降到 32／24 kbps）；新候選的 mp3 另存在 <out>/cand/（不進版控）。
"""

import argparse
import base64
import html
import json
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "produce"))
sys.path.insert(0, str(HERE.parent / "r2"))
import consistency as C  # noqa: E402
from analyze_pilot import VOICE_LABEL, load_npz, load_takes  # noqa: E402
from build_page_r2 import CSS  # noqa: E402
from postprocess_r4 import to_mp3  # noqa: E402

E = lambda s: html.escape(str(s))  # noqa: E731
MAX_BYTES = 15_000_000
ORDER = ["rin_A", "hare_D", "mirai_A", "sensei_A", "kuro_A", "npc_woman_A", "npc_girl_A", "npc_boy_A"]
EXTRA_CSS = (".grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:8px 0}@media(max-width:1000px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:560px){.grid{grid-template-columns:1fr}}"
             ".cell{border:1px solid var(--line);border-radius:10px;padding:8px 10px;background:var(--bg);font-size:13px}.cell.old{border-color:var(--acc2)}.cell.ok{border-color:var(--ok)}.cell.bad{border-color:var(--warn)}"
             ".cell audio{width:100%;margin:4px 0}.m{color:var(--mute);font-size:12px;line-height:1.5}.tag{display:inline-block;font-size:12px;border:1px solid var(--acc2);color:var(--acc2);border-radius:99px;padding:0 8px;margin:0 4px 2px 0}"
             ".tag.w{border-color:var(--warn);color:var(--warn)}.tag.g{border-color:var(--ok);color:var(--ok)}table{border-collapse:collapse;font-size:13px;margin:8px 0}td,th{border:1px solid var(--line);padding:3px 8px;text-align:right}th:first-child,td:first-child{text-align:left}"
             ".anchor{border:2px solid var(--acc);border-radius:12px;padding:10px 14px;margin:8px 0 14px;background:var(--card)}.sub{font-size:12px;color:var(--mute)}.nav a{margin-right:10px;font-size:13px}")


def b64(path, kbps=None):
    path = Path(path)
    if kbps:
        import subprocess

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.mp3"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-ac", "1", "-c:a", "libmp3lame", "-b:a", f"{kbps}k", str(out)], check=True)
            return "data:audio/mpeg;base64," + base64.b64encode(out.read_bytes()).decode("ascii")
    return "data:audio/mpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def audio(path, kbps=None):
    return f'<audio controls preload="none" src="{b64(path, kbps)}"></audio>'


def convert_all(work, cand_dir, takes, jobs=4):
    """新候選 wav → 上線格式 mp3（量產的 to_mp3）。已轉過的跳過。回傳 {(id, cand): 後處理指標}。"""
    cand_dir.mkdir(parents=True, exist_ok=True)

    def one(t):
        sc, key = t["id"].split("/")
        wav = work / "wav" / sc / f"{key}__c{t['cand']}.wav"
        dst = cand_dir / sc / f"{key}__c{t['cand']}.mp3"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.stat().st_mtime >= wav.stat().st_mtime:
            return (t["id"], t["cand"]), None
        return (t["id"], t["cand"]), to_mp3(wav, dst)

    with ThreadPoolExecutor(jobs) as ex:
        return dict(ex.map(one, takes))


def sims_text(sims):
    return "／".join(f"{k} {v:.3f}" for k, v in sims.items()) if sims else "—"


def build(a, kbps=None):
    work, out, public = Path(a.work), Path(a.out), Path(a.public)
    plan = json.loads((HERE / "pilot_plan.json").read_text(encoding="utf-8"))
    refs = json.loads((HERE / "refs.json").read_text(encoding="utf-8"))["voices"]
    res = json.loads(Path(a.analysis).read_text(encoding="utf-8"))
    takes = load_takes(work / "takes.jsonl")
    by_line = {}
    for t in takes:
        by_line.setdefault(t["id"], []).append(t)
    old_rows, _, old_enc = load_npz(work / "embs_old.npz")
    _, av, anc = load_npz(work / "anchors.npz")
    encs = res["encoders"]
    old_idx = {r["id"]: i for i, r in enumerate(old_rows)}

    def old_sims(lid, voice):
        i = old_idx.get(lid)
        if i is None:
            return {}
        return {e: round(float(C.anchor_sims(old_enc[e][i : i + 1], anc[e][av.index(voice)])[0]), 3) for e in encs if not np.isnan(old_enc[e][i]).any()}

    prim = res["primary_encoder"]
    cons = res["consistency"][prim]
    rows = []
    for v in ORDER:
        o, n = cons["old_all"]["per_voice"].get(v, {}), cons["new_all"]["per_voice"].get(v, {})
        if not n:
            continue
        g = lambda d, k, f: (d.get(k) or {}).get(f)  # noqa: E731
        f = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
        rows.append(f"<tr><td>{E(VOICE_LABEL.get(v, v))} <span class='sub'>{v}</span></td><td>{g(o, 'anchor_sim', 'n')}</td><td>{f(g(o, 'anchor_sim', 'median'))}</td><td>{f(g(o, 'anchor_sim', 'p10'))}</td><td>{f(g(o, 'pair_diff_line', 'median'))}</td><td>{f(g(o, 'pair_diff_line', 'p10'))}</td>"
                    f"<td>{g(n, 'anchor_sim', 'n')}</td><td>{f(g(n, 'anchor_sim', 'median'))}</td><td>{f(g(n, 'anchor_sim', 'p10'))}</td><td>{f(g(n, 'pair_diff_line', 'median'))}</td><td>{f(g(n, 'pair_diff_line', 'p10'))}</td></tr>")
    strength = "".join(f"<tr><td>{e}</td><td>{s['new_id_accuracy']}</td><td>{s['old_id_accuracy']}</td><td>{s['new_id_margin']}</td><td>{s['old_id_margin']}</td></tr>" for e, s in res["encoder_strength"].items())
    rep = res.get("report", {})
    head = (f"<div class='anchor'><h3>這一頁在比什麼</h3><p>舊版＝目前上線（public/audio/voice）的成品，設計模式、每句重新設計聲音；新版＝Voice Design → Clone：Qwen3-TTS-12Hz-1.7B-Base（Apache-2.0）以<b>你選定的那段錄音＋逐字稿</b>當參考（ICL），"
            f"每個角色所有台詞都從同一個說話人條件出發。每句 3 個候選（前兩個取樣溫度 0.9，第三個 0.7）。複製模式<b>沒有情緒指令</b>，情緒只能靠文字與標點，本次優先順序是「音色一致」＞「情緒起伏」。"
            f"新版與舊版都用同一個後處理（−16.7 LUFS、48 kbps mp3）；相似度的新版嵌入也先過一次 48 kbps mp3 編解碼，和舊版公平。</p>"
            f"<p class='m'>硬體 {E(res.get('hardware') or rep.get('gpu'))}／{E(rep.get('precision'))}；{rep.get('takes')} 個候選；CU 用量 {E(res.get('cu_used'))}；說話人編碼器 {E(', '.join(encs))}（主編碼器 {E(prim)}）。</p></div>"
            f"<h3>一致性總表（編碼器 {E(prim)}；對錨點的相似度與同角色不同句的兩兩相似度；越高越像、p10 越高代表「最不像的那 10%」也不離譜）</h3>"
            f"<table><tr><th rowspan=2>角色</th><th colspan=5>舊版（全部成品）</th><th colspan=5>新版（試產候選）</th></tr><tr><th>n</th><th>錨點 中位</th><th>錨點 p10</th><th>兩兩 中位</th><th>兩兩 p10</th><th>n</th><th>錨點 中位</th><th>錨點 p10</th><th>兩兩 中位</th><th>兩兩 p10</th></tr>{''.join(rows)}</table>"
            f"<h3>編碼器強度（8 個聲音的錨點中，take 的最近錨點是不是自己的聲音；間隔＝自己的相似度 − 最像的別人）</h3><table><tr><th>編碼器</th><th>新版 正確率</th><th>舊版 正確率</th><th>新版 間隔</th><th>舊版 間隔</th></tr>{strength}</table>")
    nav, secs = [], []
    n_cards = 0
    for v in ORDER:
        lines = [l for l in plan["lines"] if l["voice"] == v]
        if not lines:
            continue
        r = refs[v]
        anchor_mp3 = HERE.parent / "anchors" / f"{v}.mp3"
        nav.append(f'<a href="#v-{v}">{E(VOICE_LABEL.get(v, v))}</a>')
        rc = (res.get("refs_check") or {}).get(v, {})
        s = (f"<section class='char' id='v-{v}'><h2>{E(VOICE_LABEL.get(v, v))} <span class='sub'>{v}</span></h2>"
             f"<div class='anchor'><b>錨點（你選定的那段錄音）</b>　{E(r['source'])}｜{r['duration_s']} s<br>{audio(anchor_mp3, kbps)}"
             f"<div class='m'>逐字稿（送進複製模式的 ref_text）：{E(r['ref_text'])}　｜　ASR 核對：「{E(rc.get('asr_text', '—'))}」拼音 CER {rc.get('cer_pinyin', '—')}、語種 {E(rc.get('sv_lang', '—'))}、F0 {rc.get('f0_median_hz', '—')} Hz</div></div>")
        for l in lines:
            sc, key = l["id"].split("/")
            n_cards += 1
            ts = sorted(by_line.get(l["id"], []), key=lambda t: t["cand"])
            ln_tags = "".join(f"<span class='tag'>{E(t)}</span>" for t in l["tags"])
            s += (f"<div class='line'><h4>{E(l['id'])} <span class='tag g'>{E(l['why'])}</span>{ln_tags}</h4><div class='txt'>{E(l['text'])}</div>"
                  f"<div class='m'>送進 TTS：{E(ts[0]['text_tts']) if ts else '—'}</div><div class='grid'>")
            cur = public / sc / f"{key}.mp3"
            os_ = old_sims(l["id"], v)
            old_f0 = next((x["f0"] for x in old_rows if x["id"] == l["id"]), None)
            s += (f"<div class='cell old'><span class='tag'>舊版（目前上線）</span>{audio(cur, kbps) if cur.exists() else '（找不到）'}"
                  f"<div class='m'>F0 {old_f0 if old_f0 is not None else '—'} Hz｜相似度 {E(sims_text(os_))}</div></div>")
            for t in ts:
                cmp3 = Path(a.out) / "cand" / sc / f"{key}__c{t['cand']}.mp3"
                tags = "<span class='tag g'>守門通過</span>" if t["passed"] else f"<span class='tag w'>未過：{E('、'.join(t['fails']))}</span>"
                s += (f"<div class='cell {'ok' if t['passed'] else 'bad'}'><span class='tag'>新版 c{t['cand']}｜T={t['temp']}</span>{tags}{audio(cmp3, kbps)}"
                      f"<div class='m'>CER(拼音) {t['cer']:.3f}｜F0 {t['f0_median_hz']:.0f} Hz｜{t['duration_s']:.2f}s｜相似度 {E(sims_text(t['sims']))}</div><div class='m'>ASR：{E(t['asr_text'])}</div></div>")
            s += "</div></div>"
        secs.append(s + "</section>")
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>聲音複製試產 · 直到你找到我</title><style>{CSS}{EXTRA_CSS}</style></head><body>'
            f'<header><h1>聲音複製試產：舊版成品 vs 新版候選</h1><p class="lead">單一檔案、音檔全部內嵌（{n_cards} 句）。每個角色最上方是你選定的錨點。</p>{head}<div class="nav">{"".join(nav)}</div></header><main>{"".join(secs)}</main></body></html>'), n_cards


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--analysis", required=True)
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    takes = load_takes(work / "takes.jsonl")
    print(f"候選 {len(takes)} 個 → 轉上線格式 mp3 …")
    convert_all(work, out / "cand", takes, a.jobs)
    page, kbps = None, None
    for k in (None, 32, 24):
        page, n = build(a, k)
        kbps = k
        if len(page.encode("utf-8")) <= MAX_BYTES:
            break
    dst = out / "index_單檔版.html"
    dst.write_text(page, encoding="utf-8")
    rel = re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page)
    print(f"wrote {dst} {dst.stat().st_size / 1e6:.2f} MB（內嵌副本 {'原檔 48 kbps' if kbps is None else f'{kbps} kbps'}）；audio {page.count('<audio')} 個；相對路徑殘留：{rel[:3] or '無'}")
    if dst.stat().st_size > MAX_BYTES or rel:
        sys.exit("頁面超過 15MB 或有相對路徑")


if __name__ == "__main__":
    main()

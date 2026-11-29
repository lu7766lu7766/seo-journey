"""參考句 A/B 試聽頁（單一 HTML 檔：所有 mp3 以 base64 內嵌，沒有任何相對路徑——使用者的檢視器播不了相對路徑的音檔，這是硬性要求）。

這一輪沒有 Gemini（額度用完），由使用者親自聽，所以頁面以「好比較」為先：
  * 每個聲音一區，開頭用一兩句白話寫「要比較什麼」；
  * 區塊最上方並排播放各個參考版本（現行錨點、替代參考句、收緊頭尾），附逐字稿與 F0；
  * 每個測試句一列：舊版成品｜現行錨點版（2 候選）｜替代版（各 2 候選）。候選一律是「T=0.9」「T=0.7」各一個，每個都標 CER、F0、對現行錨點的相似度、句首吸氣裁掉多少；
  * 頁尾有一張選擇表（純顯示）：每個角色要用哪個參考版本，另附各版本的機器指標摘要。
所有新舊候選都經過同一個流程：breath.strip（句首／句尾吸氣能裁乾淨的就裁）→ 量產的 postprocess_r4.to_mp3（去頭尾靜音、短句壓縮、−16.7 LUFS、48 kbps）。舊版成品是 public/audio/voice 的現成 mp3。

用法：python3 build_page_ab.py --pilot <work/clone_pilot> --ab <work/clone_ab> --out <voice-clone-ab> --analysis <out>/analysis_ab.json [--public public/audio/voice]
輸出：<out>/index_單檔版.html（超過 15 MB 自動把內嵌副本降到 32／24 kbps）；轉好的 mp3 在 <out>/cand_ab/（不進版控）。
"""

import argparse
import base64
import html
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "produce"))
sys.path.insert(0, str(HERE.parent / "r2"))
import breath  # noqa: E402
from build_page_r2 import CSS  # noqa: E402
from postprocess_r4 import to_mp3  # noqa: E402

E = lambda s: html.escape(str(s))  # noqa: E731
MAX_BYTES = 15_000_000
ORDER = ["hare_D", "mirai_A", "kuro_A", "npc_boy_A", "npc_woman_A", "rin_A"]
VOICE_LABEL = {"rin_A": "凜", "hare_D": "晴", "mirai_A": "未來", "kuro_A": "翔", "npc_woman_A": "NPC 成年女性（圖書館員）", "npc_boy_A": "NPC 少年（籃球社／天文社社長）"}
ARM_SHORT = {"cur": "現行錨點", "alt1": "替代 1", "alt2": "替代 2", "tight": "收緊頭尾"}
CSS_AB = (".grid{display:grid;gap:10px;margin:8px 0;align-items:start}.col{border:1px solid var(--line);border-radius:10px;padding:8px;background:var(--bg);min-width:0}.col.old{border-color:var(--acc2)}.col h5{margin:0 0 6px;font-size:13px}"
          ".cell{border-top:1px dashed var(--line);padding:6px 0;font-size:12px}.cell:first-of-type{border-top:0}.cell audio{width:100%;height:34px}.m{color:var(--mute);font-size:12px;line-height:1.5}.bad{color:var(--warn)}.ok{color:var(--ok)}"
          ".tag{display:inline-block;font-size:12px;border:1px solid var(--acc2);color:var(--acc2);border-radius:99px;padding:0 8px;margin:0 4px 2px 0}.tag.g{border-color:var(--ok);color:var(--ok)}"
          "table{border-collapse:collapse;font-size:13px;margin:8px 0}td,th{border:1px solid var(--line);padding:3px 8px;text-align:left;vertical-align:top}.refs td audio{width:260px;height:34px}"
          ".intro{background:var(--card);border-left:4px solid var(--acc);padding:8px 14px;margin:10px 0;font-size:15px}.nav a{margin-right:10px;font-size:13px}@media(max-width:760px){.grid{grid-template-columns:1fr!important}}")


def b64(path, kbps=None):
    path = Path(path)
    if kbps:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.mp3"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-ac", "1", "-c:a", "libmp3lame", "-b:a", f"{kbps}k", str(out)], check=True)
            return "data:audio/mpeg;base64," + base64.b64encode(out.read_bytes()).decode("ascii")
    return "data:audio/mpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def audio(path, kbps=None):
    return f'<audio controls preload="none" src="{b64(path, kbps)}"></audio>'


def arm_short(arm):
    return ARM_SHORT.get(arm.split("@")[1], arm.split("@")[1])


def convert_all(pilot, ab, out, plan, refs, jobs=4):
    """所有要放進頁面的音檔 → 上線格式 mp3（cand_ab/）。回傳 {key: (Path, 裁切資訊)}。key＝('cand', arm, id, cand) 或 ('ref', arm)。"""
    pilot, ab, out = Path(pilot), Path(ab), Path(out)
    (out / "cand_ab").mkdir(parents=True, exist_ok=True)
    tasks = []
    for l in plan["lines"]:
        sc, key = l["id"].split("/")
        for cand, pc in ((0, 0), (1, 2)):  # @cur：試產的 c0（T0.9）與 c2（T0.7）
            tasks.append((("cand", f"{l['voice']}@cur", l["id"], cand), pilot / "wav" / sc / f"{key}__c{pc}.wav", out / "cand_ab" / sc / f"{key}__cur__c{cand}.mp3", True))
        for arm in plan["arms"][l["voice"]]:
            if arm.endswith("@cur"):
                continue
            tag = arm.split("@")[1]
            for cand in (0, 1):
                tasks.append((("cand", arm, l["id"], cand), ab / "wav" / sc / f"{key}__{tag}__c{cand}.wav", out / "cand_ab" / sc / f"{key}__{tag}__c{cand}.mp3", False))
    for arm, m in refs.items():
        tasks.append((("ref", arm), HERE / m["file"], out / "cand_ab" / "refs" / f"{arm.replace('@', '_')}.mp3", False))

    def one(t):
        k, src, dst, do_strip = t
        if not Path(src).exists():
            return k, (None, None)
        dst.parent.mkdir(parents=True, exist_ok=True)
        info = None
        s = src
        if do_strip:
            w, sr = sf.read(src, dtype="float32")
            w2, info = breath.strip(w, sr)
            s = dst.with_suffix(".strip.wav")
            sf.write(s, w2, sr, subtype="PCM_16")
        if not (dst.exists() and dst.stat().st_mtime >= Path(s).stat().st_mtime):
            to_mp3(s, dst)
        if do_strip:
            Path(s).unlink(missing_ok=True)
        return k, (dst, info)

    with ThreadPoolExecutor(jobs) as ex:
        return dict(ex.map(one, tasks))


def take_index(pilot, ab):
    pt = {(t["id"], t["cand"]): t for t in map(json.loads, (Path(pilot) / "takes.jsonl").read_text(encoding="utf-8").splitlines())}
    at = {}
    if (Path(ab) / "takes.jsonl").exists():
        for t in map(json.loads, (Path(ab) / "takes.jsonl").read_text(encoding="utf-8").splitlines()):
            at[(t["id"], t["arm"], t["cand"])] = t
    return pt, at


def cell(arm, lid, cand, conv, pt, at, vcfg, enc, kbps):
    key = ("cand", arm, lid, cand)
    path, sinfo = conv.get(key, (None, None))
    temp = (0.9, 0.7)[cand]
    if arm.endswith("@cur"):
        t = pt.get((lid, 0 if cand == 0 else 2))
        if t is None:
            return ""
        rng = vcfg["voices"][t["voice"]]["f0"]
        fails = [f for f in t["fails"] if not f.startswith("f0_")]
        if t["nchar"] > 1 and (t["f0_median_hz"] < rng[0] or t["f0_median_hz"] > rng[1]):
            fails.append("f0_low" if t["f0_median_hz"] < rng[0] else "f0_high")
        sim = t["sims"].get(enc)
        trimmed = (sinfo or {}).get("lead", {}).get("trimmed") if sinfo and sinfo.get("ok") else None
        left = bool(sinfo and sinfo.get("breath_left"))
        detected = bool(sinfo and sinfo.get("ok") and sinfo["lead"]["breath"])
        run = (sinfo or {}).get("lead", {}).get("run_ms") if sinfo and sinfo.get("ok") else None
    else:
        t = at.get((lid, arm, cand))
        if t is None:
            return '<div class="cell m">（沒有這個候選）</div>'
        fails = t["fails"]
        sim = t["sims_cur"].get(enc)
        b = t.get("breath") or {}
        lead = b.get("lead") or {}
        detected, trimmed, left, run = bool(lead.get("breath")), lead.get("trimmed"), bool(b.get("breath_left")), lead.get("run_ms")
    f0, cer, dur = t["f0_median_hz"], t["cer"], t["duration_s"]
    br = ""
    if detected:
        br = f'<span class="{"bad" if left else "ok"}">｜句首吸氣 {run:.0f} ms：' + ("裁不乾淨（已標記）" if left else f"已裁掉 {trimmed:.2f} s") + "</span>"
    status = '<span class="ok">守門通過</span>' if not fails else f'<span class="bad">未過：{E("、".join(fails))}</span>'
    ap = audio(path, kbps) if path else '<div class="m">（找不到音檔）</div>'
    return f'<div class="cell"><b>T={temp}</b> {status}{ap}<div class="m">CER {cer:.3f}｜F0 {f0:.0f} Hz｜{dur:.2f}s｜像現行錨點 {sim:.2f}{br}</div></div>'


def build(a, conv, kbps=None):
    out = Path(a.out)
    plan = json.loads((HERE / "ab_plan.json").read_text(encoding="utf-8"))
    refs = json.loads((HERE / "ab_refs.json").read_text(encoding="utf-8"))["arms"]
    vcfg = json.loads((HERE / "voices_clone.json").read_text(encoding="utf-8"))
    res = json.loads(Path(a.analysis).read_text(encoding="utf-8"))
    pt, at = take_index(a.pilot, a.ab)
    public = Path(a.public)
    enc = res["encoder"]
    nav, secs, pick_rows = [], [], []
    n_lines = 0
    for v in ORDER:
        lines = [l for l in plan["lines"] if l["voice"] == v]
        if not lines:
            continue
        arms = plan["arms"][v]
        vs = res["voices"].get(v, {}).get("arms", {})
        nav.append(f'<a href="#v-{v}">{E(VOICE_LABEL.get(v, v))}</a>')
        s = f"<section class='char' id='v-{v}'><h2>{E(VOICE_LABEL.get(v, v))} <span class='m'>{v}</span></h2><div class='intro'>{E(plan['intro'][v])}</div>"
        s += "<h4>參考版本（先聽這些：每個候選都是以其中一個當「說話人條件」生成的）</h4><table class='refs'><tr><th>版本</th><th>說明</th><th>逐字稿</th><th>秒數／F0</th><th>聽</th></tr>"
        for arm in arms:
            m = refs[arm]
            p, _ = conv.get(("ref", arm), (None, None))
            rc = (res.get("refs_check") or {}).get(arm) or {}
            f0 = rc.get("f0_median_hz")
            s += (f"<tr><td><b>{E(arm_short(arm))}</b><br><span class='m'>{E(m['label'])}</span></td><td>{E(m['note'])}</td><td>{E(m['ref_text'])}<div class='m'>ASR 核對：拼音 CER {rc.get('cer_pinyin', '—')}</div></td>"
                  f"<td>{m['duration_s']} s<br>{f'{f0:.0f} Hz' if f0 else '—'}</td><td>{audio(p, kbps) if p else '—'}</td></tr>")
        s += "</table>"
        ncol = 1 + len(arms)
        for l in lines:
            n_lines += 1
            sc, key = l["id"].split("/")
            tags = "".join(f"<span class='tag'>{E(t)}</span>" for t in l["tags"])
            s += f"<div class='line'><h4>{E(l['id'])} <span class='tag g'>{E(l['why'])}</span>{tags}</h4><div class='txt'>{E(l['text'])}</div><div class='grid' style='grid-template-columns:repeat({ncol},minmax(0,1fr))'>"
            cur = public / sc / f"{key}.mp3"
            s += f"<div class='col old'><h5>舊版成品（目前上線）</h5>{audio(cur, kbps) if cur.exists() else '（找不到）'}<div class='m'>設計模式，每句重新設計聲音</div></div>"
            for arm in arms:
                s += f"<div class='col'><h5>{E(arm_short(arm))}</h5>" + cell(arm, l["id"], 0, conv, pt, at, vcfg, enc, kbps) + cell(arm, l["id"], 1, conv, pt, at, vcfg, enc, kbps) + "</div>"
            s += "</div></div>"
        s += "<h4>機器指標摘要（輔助；音色、情緒要用耳朵判斷）</h4><table><tr><th>版本</th><th>參考錄音本身像現行錨點</th><th>候選</th><th>守門通過</th><th>像現行錨點（中位／p10）</th><th>同角色不同句相似度（中位／p10）</th><th>F0 p10／中位／p90</th><th>F0 寬度</th><th>句首有吸氣</th><th>CER 平均</th></tr>"
        for arm in arms:
            st = vs.get(arm)
            if not st:
                continue
            f = lambda x: "—" if x is None else f"{x:.2f}"  # noqa: E731
            rv = (st.get("ref_vs_cur") or {}).get(enc)
            s += (f"<tr><td>{E(arm_short(arm))}</td><td>{'—' if rv is None else f'{rv:.2f}'}</td><td>{st['n']}</td><td>{st['pass_rate'] * 100:.0f}%</td><td>{f(st['sim_cur'].get('median'))}／{f(st['sim_cur'].get('p10'))}</td><td>{f(st['pair_diff_line'].get('median'))}／{f(st['pair_diff_line'].get('p10'))}</td>"
                  f"<td>{st['f0']['p10']:.0f}／{st['f0']['median']:.0f}／{st['f0']['p90']:.0f}</td><td>{st['f0']['spread']}</td><td>{(st['breath_lead_rate'] or 0) * 100:.0f}%</td><td>{st['cer_mean']}</td></tr>")
        s += "</table></section>"
        secs.append(s)
        pick_rows.append((v, arms))
    sel = "<h3>你的選擇（純顯示，勾好後告訴導演即可）</h3><table><tr><th>角色</th><th>用哪個參考版本？</th><th>備註</th></tr>"
    for v, arms in pick_rows:
        sel += f"<tr><td>{E(VOICE_LABEL.get(v, v))}</td><td>" + "　".join(f"<label><input type='radio' name='pick-{v}'> {E(arm_short(x))}</label>" for x in arms) + "　<label><input type='radio' name='pick-" + v + "'> 都不要，再想想</label></td><td><input type='text' size='36' placeholder='想說的話'></td></tr>"
    sel += "<tr><td>千尋、NPC 少女</td><td>不換（現行錨點）</td><td>Gemini 評為可直接量產</td></tr></table>"
    head = ("<div class='intro'><b>怎麼聽：</b>每個角色一區。先聽最上面的「參考版本」，再逐句比較——左邊是舊版成品，右邊是新版的各個參考版本（每個版本各兩個候選，T=0.9 與 T=0.7 只是取樣隨機性的差別，兩個都不錯就說明這個版本穩）。"
            "要比較的重點寫在每區開頭。候選的句首吸氣若能裁乾淨已經裁掉（標在候選下方）；機器指標只是輔助。</div>"
            f"<p class='m'>{res.get('report', {}).get('gpu', '')}／{res.get('report', {}).get('precision', '')}；CU 用量 {E(res.get('cu_used'))}；說話人編碼器 {E(enc)}。</p>")
    return (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>參考句 A/B · 直到你找到我</title><style>{CSS}{CSS_AB}</style></head><body>'
            f'<header><h1>參考句 A/B：同一批句子，換不同的參考錄音</h1><p class="lead">單一檔案、音檔全部內嵌（{n_lines} 句）。</p>{head}<div class="nav">{"".join(nav)}</div></header><main>{"".join(secs)}<section class="char">{sel}</section></main></body></html>'), n_lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--ab", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--analysis", required=True)
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = json.loads((HERE / "ab_plan.json").read_text(encoding="utf-8"))
    refs = json.loads((HERE / "ab_refs.json").read_text(encoding="utf-8"))["arms"]
    print("轉上線格式 mp3 …")
    conv = convert_all(a.pilot, a.ab, out, plan, refs, a.jobs)
    page = None
    kbps = None
    for k in (None, 32, 24):
        page, n = build(a, conv, k)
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

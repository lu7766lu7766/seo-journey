"""第七輪（本機）：VM 取回的候選 WAV → 每句 3 個最好的候選 mp3。

  <work>/raw/cand_wav/<sceneId>/<key>__<方案>__tNN.wav ＋ .json（＋ _raw.wav：裁切前的原檔）   （produce_r7.py 的輸出，run_r7.sh 解開）
  →  <out>/cand/<sceneId>/<key>__c<N>.mp3         試聽與正式用的成品（postprocess_r4.to_mp3；裁切方案是「裁切後」）
     <out>/cand/_src/<sceneId>/<key>__c<N>.mp3    128 kbps 來源檔（< 200KB）：apply_picks.py 選中後複製成 pin，再用同一個 to_mp3 轉成正式檔
     <out>/cand/_raw/<sceneId>/<key>__c<N>.mp3    裁切方案的「裁切前原檔」（含前綴；同樣過 to_mp3 讓響度可比），供試聽頁對照
     <out>/cand/<sceneId>/<key>.json              這一句所有候選的資料（apply_picks.py 與試聽頁共用；欄位與第六輪相容，另有 round=7、trim、head_asr）
     <out>/finalize_summary.json

挑選（`rank_candidates`）：先看是否通過全部守門（含句首縮寫 ASR），再看方案的句首 ASR 成功率（高者優先），再看拼音 CER、說話人相似度；
同一個方案最多 2 個（要有多樣性；不足 3 個才放寬）；只有句首 ASR 念對的 take 才會是候選（句首念錯的一律不給人聽）。

用法：python3 finalize_r7.py --work /tmp/seo-journey-audio/voice-r7/work --out /tmp/seo-journey-audio/voice-r7 [--hardware L4] [--cu-base 265.31] [--cu-used 0.4]
"""

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from finalize_r6 import cu_balance, src_mp3  # noqa: E402
import subprocess  # noqa: E402

from postprocess_r4 import BAND, TARGET_LUFS, TP_MAX, TP_PRE, measure, to_mp3  # noqa: E402

N_KEEP = 3
MAX_PER_SCHEME = 2


COUNTERS = ("takes", "head_ok", "trim_fail", "head_leak", "head_blocked", "head_miss", "passed", "errors")


def merge_by_scheme(reports):
    """多次執行（report.json、report_2.json…）的 by_scheme 合併：計數相加、成功率重算、pruned 任一次為真就算。"""
    out = {}
    for r in reports:
        for sid, v in (r.get("by_scheme") or {}).items():
            o = out.setdefault(sid, {k: 0 for k in COUNTERS} | {"pruned": False})
            for k in COUNTERS:
                o[k] += v.get(k, 0)
            o["pruned"] = o["pruned"] or bool(v.get("pruned"))
    for o in out.values():
        o["head_ok_rate"] = round(o["head_ok"] / max(1, o["takes"]), 3)
        o["pass_rate"] = round(o["passed"] / max(1, o["takes"]), 3)
    return out


def raw_mp3(wav, dst):
    """裁切前原檔 → 對照用 mp3：**不去靜音**（時間軸要和 VM 端量到的切點一致），只做增益讓響度接近成品（−16.7 LUFS、TP ≤ −2.4 dBTP），64 kbps。"""
    lufs, tp = measure(wav)
    gain = min(TARGET_LUFS - lufs, TP_PRE - tp)
    r = subprocess.run(["ffmpeg", "-hide_banner", "-y", "-v", "error", "-i", str(wav), "-af", f"volume={gain:.2f}dB", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "64k", str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-400:])


def rank_candidates(metas, rates, n=N_KEEP, per_scheme=MAX_PER_SCHEME):
    """metas：[(json 路徑, meta)]；rates：{方案: 句首 ASR 成功率}。回傳排好序的前 n 個。"""

    def key(t):
        m = t[1]
        mm = m.get("metrics") or {}
        return (not m["passed"], -rates.get(m["scheme"], 0.0), mm.get("cer", 1.0), -(mm.get("anchor_sim") or 0.0), m.get("penalty", 0.0), m["take"])

    pool = sorted((t for t in metas if t[1].get("head") == "ok"), key=key)
    picked, per = [], {}
    for t in pool:  # 第一輪：每個方案最多 per_scheme 個
        if len(picked) >= n:
            break
        if per.get(t[1]["scheme"], 0) < per_scheme:
            picked.append(t)
            per[t[1]["scheme"]] = per.get(t[1]["scheme"], 0) + 1
    for t in pool:  # 第二輪：不足 n 個才放寬
        if len(picked) >= n:
            break
        if t not in picked:
            picked.append(t)
    # 排序：先通過全部守門、再依方案順序（成功率高者在前）、再依 take
    return sorted(picked, key=lambda t: (not t[1]["passed"], -rates.get(t[1]["scheme"], 0.0), t[1]["scheme"], t[1]["take"]))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--plan", default=str(HERE / "r7_plan.json"))
    ap.add_argument("--hardware", default="")
    ap.add_argument("--cu-base", type=float)
    ap.add_argument("--cu-used", type=float)
    a = ap.parse_args(argv)
    work, out = Path(a.work), Path(a.out)
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    raw = work / "raw" / "cand_wav"
    rps = [work / "report.json"] + sorted(work.glob("report_*.json"))  # 補跑（R7_TAG=_2）的報告：report_2.json…
    reports = [json.loads(p_.read_text(encoding="utf-8")) for p_ in rps if p_.exists()]
    report = dict(reports[0]) if reports else {}
    for r_, rp in zip(reports, [p_ for p_ in rps if p_.exists()]):
        log_p = rp.with_name(rp.name.replace("report", "produce_r7").replace(".json", ".log"))
        if log_p.exists():  # 舊版 produce_r7 的報告沒有 errors 欄位（第一次上 Colab 的 Evaluator.to16k 例外）→ 從 VM log 數「評測例外」
            errs = {}
            for m_ in re.finditer(r"#(\w+) 評測例外", log_p.read_text(encoding="utf-8", errors="replace")):
                errs[m_.group(1)] = errs.get(m_.group(1), 0) + 1
            for sid, v in (r_.get("by_scheme") or {}).items():
                v.setdefault("errors", errs.get(sid, 0))
    if reports:
        report["by_scheme"] = merge_by_scheme(reports)
        report["takes"] = sum(r_.get("takes") or 0 for r_ in reports)
        report["elapsed_s"] = round(sum(r_.get("elapsed_s") or 0 for r_ in reports), 1)
    rates = {sid: v["head_ok_rate"] for sid, v in report.get("by_scheme", {}).items()}
    labels = {s["id"]: s["label"] for s in plan["lines"][0]["schemes"]}
    summary = {"by_scheme": report.get("by_scheme"), "stop_reason": report.get("stop_reason"), "takes": report.get("takes"), "gpu": report.get("gpu"), "precision": report.get("precision"), "hardware": a.hardware or None, "elapsed_s": report.get("elapsed_s"),
               "gen_s_per_take": report.get("gen_s_per_take"), "eval_s_per_take": report.get("eval_s_per_take"), "load_s": report.get("load_s"), "lines": {}}
    out_of_band, over_dur = [], []
    for line in plan["lines"]:
        lid = line["id"]
        sc, key = lid.split("/")
        metas = []
        for jp in sorted((raw / sc).glob(f"{key}__*.json")) if (raw / sc).exists() else []:
            metas.append((jp, json.loads(jp.read_text(encoding="utf-8"))))
        chosen = rank_candidates(metas, rates)
        cands = []
        for n, (jp, meta) in enumerate(chosen, 1):
            wav = jp.with_suffix(".wav")
            cid = f"c{n}"
            s_dst = out / "cand" / "_src" / sc / f"{key}__{cid}.mp3"
            dst = out / "cand" / sc / f"{key}__{cid}.mp3"
            dst.parent.mkdir(parents=True, exist_ok=True)
            src_mp3(wav, s_dst)
            st = to_mp3(s_dst, dst)
            raw_file = None
            rawwav = jp.with_name(jp.stem + "_raw.wav")
            if meta.get("has_raw") and rawwav.exists():
                r_dst = out / "cand" / "_raw" / sc / f"{key}__{cid}.mp3"
                r_dst.parent.mkdir(parents=True, exist_ok=True)
                raw_mp3(rawwav, r_dst)  # 不去靜音（時間軸與切點一致），響度調到接近成品，試聽時音量才可比
                raw_file = f"_raw/{sc}/{key}__{cid}.mp3"
            if not (BAND[0] <= st["lufs"] <= BAND[1] and st["true_peak_dbtp"] <= TP_MAX):
                out_of_band.append(f"{lid}/{cid}")
            dur_ok = st["duration_s"] <= meta["dur_max"] + 0.05
            if not dur_ok:
                over_dur.append(f"{lid}/{cid} {st['duration_s']}>{meta['dur_max']}")
            m = meta["metrics"]
            cands.append({"cand": cid, "scheme": meta["scheme"], "scheme_label": labels.get(meta["scheme"], meta["scheme"]), "take": meta["take"], "style": meta.get("style"), "tier": 1, "text_tts": meta["text_tts"], "ref_tts": meta["ref_tts"], "emotion": meta["emotion"],
                          "passed": meta["passed"], "filler": bool(meta.get("filler")), "fails": meta["fails"], "asr_text": m["asr_text"], "head": meta["head"], "head_asr": meta.get("head_asr"), "trim": meta.get("trim"), "cer": m["cer"], "cer_edge": m.get("cer_edge"),
                          "f0_median_hz": m["f0_median_hz"], "anchor_sim": m.get("anchor_sim"), "sv_emotion": m.get("sv_emotion"), "english_warn": m.get("english_warn"), "lead_interj": m.get("lead_interj"), "raw_dur_s": meta.get("raw_dur_s"), "trim_s": meta["trim_s"],
                          "duration_s": st["duration_s"], "dur_max": meta["dur_max"], "dur_ok": dur_ok, "lufs": st["lufs"], "true_peak_dbtp": st["true_peak_dbtp"], "compress": st["compress"], "src_file": f"_src/{sc}/{key}__{cid}.mp3", "raw_file": raw_file, "size_bytes": dst.stat().st_size})
        (out / "cand" / sc).mkdir(parents=True, exist_ok=True)
        side = {"id": lid, "round": 7, "kind": line["kind"], "speaker": line["speaker"], "npc": line["npc"], "voice": line["voice"], "text": line["text"], "voice_text": line["voice_text"], "f0": line["f0"], "dur_max": line["dur_max"], "current_duration_s": line["current_duration_s"], "candidates": cands}
        (out / "cand" / sc / f"{key}.json").write_text(json.dumps(side, ensure_ascii=False, indent=1), encoding="utf-8")
        summary["lines"][lid] = {"candidates": len(cands), "passed": sum(1 for c in cands if c["passed"]), "filler": sum(1 for c in cands if not c["passed"]), "schemes": [c["scheme"] for c in cands]}
    summary["out_of_band"], summary["over_dur_max"] = out_of_band, over_dur
    summary["candidates_total"] = sum(v["candidates"] for v in summary["lines"].values())
    summary["passed_total"] = sum(v["passed"] for v in summary["lines"].values())
    base = a.cu_base
    if base is None and (work / "meta" / "cu_base.txt").exists():
        base = float((work / "meta" / "cu_base.txt").read_text().strip())
    now = None if a.cu_used is not None else cu_balance()
    summary["cu_base"], summary["cu_now"] = base, now
    summary["cu_used"] = a.cu_used if a.cu_used is not None else (round(base - now, 3) if base is not None and now is not None else None)
    (out / "finalize_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("lines", "by_scheme")}, ensure_ascii=False, indent=1))
    for lid, v in summary["lines"].items():
        print(f"  {lid}: 候選 {v['candidates']}（通過守門 {v['passed']}）{v['schemes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

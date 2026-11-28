"""第六輪（本機）：VM 取回的候選 WAV → 候選 mp3。

  <work>/raw/cand_wav/<sceneId>/<key>__<方案>__tNN.wav ＋ .json   （produce_r6.py 的輸出，run_r6.sh 解開）
  →  <out>/cand/<sceneId>/<key>__c<N>.mp3        試聽與正式用的成品（postprocess_r4.to_mp3：去靜音、−16.7 LUFS、TP ≤ −2 dBTP、48 kbps）
     <out>/cand/_src/<sceneId>/<key>__c<N>.mp3   128 kbps 來源檔（< 200KB）：選中後 apply_picks.py 把它複製成 pin，並用同一個 to_mp3 轉成正式檔，
                                                  所以「試聽到的就是上線的」（兩者是同一個函式、同一個輸入的輸出）
     <out>/cand/<sceneId>/<key>.json             這一句所有候選的資料（方案、送進 TTS 的文字、情緒指令、ASR、指標、是否通過守門）
     <out>/finalize_summary.json

候選編號 cN：依方案順序（plan 的 schemes 順序）、同方案內先通過守門的、再依 take 編號；補位的失敗版排在該方案最後並標 passed=false。

用法：python3 finalize_r6.py --work /tmp/seo-journey-audio/voice-r6/work --out /tmp/seo-journey-audio/voice-r6 [--hardware L4] [--cu-base 266.27] [--cu-used 1.07]
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from postprocess_r4 import BAND, TP_MAX, TRIM, duration, mp3_stats, to_mp3  # noqa: E402

SRC_KBPS = "128k"
SRC_MAX_BYTES = 200_000  # pins 的單檔上限（finalize_produce.py 同一個限制）


def src_mp3(wav, dst):
    """WAV → pin 來源 mp3：先去頭尾靜音（−45 dB，與正式後處理同一個門檻），128 kbps；超過 200KB 就依序降到 96／64 kbps。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    for kbps in ("128k", "96k", "64k"):
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-af", TRIM, "-ac", "1", "-c:a", "libmp3lame", "-b:a", kbps, str(dst)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-400:])
        if dst.stat().st_size < SRC_MAX_BYTES:
            return kbps
    raise RuntimeError(f"{dst} {dst.stat().st_size} bytes ≥ {SRC_MAX_BYTES}")


def cu_balance():
    r = subprocess.run(["colab", "usage"], capture_output=True, text=True)
    m = re.search(r"Current balance: ([0-9.]+)", r.stdout)
    return float(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--plan", default=str(HERE / "r6_plan.json"))
    ap.add_argument("--hardware", default="")
    ap.add_argument("--cu-base", type=float)
    ap.add_argument("--cu-used", type=float)
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    raw = work / "raw" / "cand_wav"
    report = json.loads((work / "report.json").read_text(encoding="utf-8")) if (work / "report.json").exists() else {}
    summary = {"lines": {}, "style": report.get("style"), "style_info": report.get("style_info"), "stop_reason": report.get("stop_reason"), "takes": report.get("takes"), "gpu": report.get("gpu"), "precision": report.get("precision"), "hardware": a.hardware or None,
               "elapsed_s": report.get("elapsed_s"), "gen_s_per_take": report.get("gen_s_per_take"), "eval_s_per_take": report.get("eval_s_per_take"), "load_s": report.get("load_s")}
    out_of_band, over_dur = [], []
    for line in plan["lines"]:
        lid = line["id"]
        sc, key = lid.split("/")
        cands = []
        order = {s["id"]: i for i, s in enumerate(line["schemes"])}
        metas = []
        for jp in (raw / sc).glob(f"{key}__*.json") if (raw / sc).exists() else []:
            if jp.name == f"{key}.json":
                continue
            metas.append((jp, json.loads(jp.read_text(encoding="utf-8"))))
        # 每個方案：通過守門的全留（最多 n_want 個，依 take 編號）；不足才用補位的失敗版（penalty 最小的）補到 n_want——補抽（top-up）之後，被通過版取代的舊補位就不再列出
        want = {s["id"]: s["n_want"] for s in line["schemes"]}
        picked = []
        for sid in order:
            ps = sorted((t for t in metas if t[1]["scheme"] == sid and t[1]["passed"]), key=lambda t: t[1]["take"])[: want[sid]]
            fs = sorted((t for t in metas if t[1]["scheme"] == sid and not t[1]["passed"]), key=lambda t: (t[1].get("penalty", 0), t[1]["take"]))[: max(0, want[sid] - len(ps))]
            picked += ps + fs
        metas = sorted(picked, key=lambda t: (order[t[1]["scheme"]], not t[1]["passed"], t[1]["take"]))
        for n, (jp, meta) in enumerate(metas, 1):
            wav = jp.with_suffix(".wav")
            cid = f"c{n}"
            s_dst = out / "cand" / "_src" / sc / f"{key}__{cid}.mp3"
            dst = out / "cand" / sc / f"{key}__{cid}.mp3"
            dst.parent.mkdir(parents=True, exist_ok=True)
            src_mp3(wav, s_dst)
            st = to_mp3(s_dst, dst)
            m = meta["metrics"]
            ok_band = BAND[0] <= st["lufs"] <= BAND[1] and st["true_peak_dbtp"] <= TP_MAX
            if not ok_band:
                out_of_band.append(f"{lid}/{cid}")
            dur_ok = st["duration_s"] <= meta["dur_max"] + 0.05
            if not dur_ok:
                over_dur.append(f"{lid}/{cid} {st['duration_s']}>{meta['dur_max']}")
            cands.append({"cand": cid, "scheme": meta["scheme"], "take": meta["take"], "style": meta.get("style"), "tier": meta.get("tier"), "text_tts": meta["text_tts"], "ref_tts": meta["ref_tts"], "emotion": meta["emotion"], "passed": meta["passed"], "filler": bool(meta.get("filler")),
                          "fails": meta["fails"], "asr_text": m["asr_text"], "cer": m["cer"], "cer_edge": m.get("cer_edge"), "f0_median_hz": m["f0_median_hz"], "anchor_sim": m.get("anchor_sim"), "sv_emotion": m.get("sv_emotion"), "english_warn": m.get("english_warn"), "lead_interj": m.get("lead_interj"),
                          "acro_heard": meta.get("acro_heard"), "trim_s": meta["trim_s"], "duration_s": st["duration_s"], "dur_max": meta["dur_max"], "dur_ok": dur_ok, "lufs": st["lufs"], "true_peak_dbtp": st["true_peak_dbtp"], "compress": st["compress"], "src_file": f"_src/{sc}/{key}__{cid}.mp3", "size_bytes": dst.stat().st_size})
        (out / "cand" / sc).mkdir(parents=True, exist_ok=True)
        side = {"id": lid, "kind": line["kind"], "speaker": line["speaker"], "npc": line["npc"], "voice": line["voice"], "text": line["text"], "voice_text": line["voice_text"], "f0": line["f0"], "dur_max": line["dur_max"], "current_duration_s": line["current_duration_s"], "candidates": cands}
        (out / "cand" / sc / f"{key}.json").write_text(json.dumps(side, ensure_ascii=False, indent=1), encoding="utf-8")
        summary["lines"][lid] = {"candidates": len(cands), "passed": sum(1 for c in cands if c["passed"]), "filler": sum(1 for c in cands if c["filler"]), "want": sum(s["n_want"] for s in line["schemes"]), "per_scheme": {s["id"]: sum(1 for c in cands if c["scheme"] == s["id"] and c["passed"]) for s in line["schemes"]}}
    summary["out_of_band"], summary["over_dur_max"] = out_of_band, over_dur
    summary["candidates_total"] = sum(v["candidates"] for v in summary["lines"].values())
    summary["passed_total"] = sum(v["passed"] for v in summary["lines"].values())
    summary["filler_total"] = sum(v["filler"] for v in summary["lines"].values())
    summary["want_total"] = sum(v["want"] for v in summary["lines"].values())
    base = a.cu_base
    if base is None and (work / "meta" / "cu_base.txt").exists():
        base = float((work / "meta" / "cu_base.txt").read_text().strip())
    now = cu_balance()
    summary["cu_base"], summary["cu_now"] = base, now
    summary["cu_used"] = a.cu_used if a.cu_used is not None else (round(base - now, 3) if base is not None and now is not None else None)
    (out / "finalize_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "lines"}, ensure_ascii=False, indent=1))
    for lid, v in summary["lines"].items():
        print(f"  {lid}: 通過 {v['passed']}/{v['want']}（補位 {v['filler']}）{v['per_scheme']}")


if __name__ == "__main__":
    main()

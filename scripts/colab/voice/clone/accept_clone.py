"""複製模式全量量產的一致性驗收（本機，純 numpy）：798 句的 CAM++「8 選 1 正確率」、各聲音對錨點與兩兩相似度、守門通過率、needs_review 清單、F0 分佈與最終區間。

資料來源：raw/wav/<sceneId>/<key>.json 的 sidecar（produce_clone.py 與 adopt_gemini_picks.py 寫的）：emb_campplus＝選中候選過一次 48 kbps mp3 編解碼後的 CAM++ 嵌入（與上線格式同；
不是最終 mp3 本身——最終 mp3 還會再經去靜音與響度正規化，對說話人嵌入的影響很小）。錨點＝8 個參考音檔的 CAM++ 嵌入（VM 端 anchors.npz）。對照組：舊成品（第一階段試產量到的 51.2%）。

用法：python3 accept_clone.py --raw <WORK>/raw --anchors <WORK>/anchors.npz --lines scripts/audio/voice-lines.json [--summary finalize_summary.json] [--flags review_flags.json] [--report report.json] [--out acceptance.json] [--cu-used 2.5]
"""

import argparse
import glob
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import consistency as C  # noqa: E402

OLD = {"id_accuracy": 0.512, "source": "第一階段試產：舊成品（設計模式）798 句、CAM++ 8 選 1（docs/voice-casting.md §15.4）",
       "pair_median": {"hare_D": 0.660, "kuro_A": 0.548, "mirai_A": 0.709, "rin_A": 0.640, "sensei_A": 0.704, "npc_woman_A": 0.626, "npc_girl_A": 0.694, "npc_boy_A": 0.450},
       "id_accuracy_by_voice": {"hare_D": 0.672, "kuro_A": 0.980, "mirai_A": 0.560, "rin_A": 0.313, "sensei_A": 0.528, "npc_woman_A": 0.385, "npc_girl_A": 0.071, "npc_boy_A": 0.091}}


def load_sidecars(raw):
    out = []
    for p in sorted(glob.glob(str(Path(raw) / "wav" / "*" / "*.json"))):
        m = json.loads(Path(p).read_text(encoding="utf-8"))
        if "@" in m["id"] or m.get("status") not in ("done", "needs_review") or not m.get("emb_campplus"):
            continue
        out.append(m)
    return out


def accept(raw, anchors_npz, summary=None, flags=None, report=None, vcfg=None, cu_used=None):
    side = load_sidecars(raw)
    z = np.load(anchors_npz, allow_pickle=False)
    names = json.loads(str(z["voices"]))
    anchors = {v: z["campplus"][i] for i, v in enumerate(names)}
    emb = np.stack([np.asarray(s["emb_campplus"], dtype=np.float64) for s in side])
    voices = [s["voice"] for s in side]
    ids = [s["id"] for s in side]
    f0 = [s["metrics"].get("f0_median_hz", 0) for s in side]
    g = C.analyze_group(emb, voices, ids, anchors, f0)
    res = {"n": len(side), "cu_used": cu_used, "encoder": "campplus", "id_accuracy": g["id_accuracy"], "id_margin": g["id_margin"], "old": OLD, "per_voice": {}, "report": report or {}}
    for v, d in g["per_voice"].items():
        ss = [s for s in side if s["voice"] == v]
        nr = [s for s in ss if s["status"] == "needs_review"]
        fv = [s["metrics"]["f0_median_hz"] for s in ss if s["metrics"].get("f0_median_hz", 0) > 0]
        res["per_voice"][v] = {"lines": len(ss), "done": len(ss) - len(nr), "needs_review": len(nr), "pass_rate": round((len(ss) - len(nr)) / len(ss), 4), "gemini_picks": sum(str(s.get("source", "")).startswith("gemini-pick") for s in ss),
                               "takes_mean": round(float(np.mean([s["attempts"] for s in ss])), 2), "anchor_sim": d["anchor_sim"], "pair_diff_line": d["pair_diff_line"], "id_accuracy": d["id_accuracy"],
                               "old_pair_median": OLD["pair_median"].get(v), "old_id_accuracy": OLD["id_accuracy_by_voice"].get(v),
                               "f0_p1_median_p99": [round(float(np.percentile(fv, 1)), 1), round(float(np.median(fv)), 1), round(float(np.percentile(fv, 99)), 1)] if fv else None, "f0_range": (vcfg or {}).get("voices", {}).get(v, {}).get("f0")}
    nr_all = [s for s in side if s["status"] == "needs_review"]
    res["needs_review"] = {"count": len(nr_all), "by_reason": dict(Counter(f for s in nr_all for f in s.get("fails", []))), "ids": [{"id": s["id"], "voice": s["voice"], "fails": s.get("fails"), "text": s["voice_text"], "asr": s["metrics"].get("asr_text")} for s in nr_all]}
    res["takes"] = {"total": int(sum(s["attempts"] for s in side if not str(s.get("source", "")).startswith("gemini-pick"))), "per_line_generated": round(float(np.mean([s["attempts"] for s in side if not str(s.get("source", "")).startswith("gemini-pick")])), 2)}
    if summary:
        res["finalize"] = {k: summary.get(k) for k in ("lines_in_script", "lines_with_voice", "keys_verified", "lufs_min", "lufs_max", "true_peak_max_dbtp", "out_of_range", "key_errors", "counts", "total_mb", "total_duration_s")}
    if flags:
        res["gemini_pick_machine_fail"] = flags.get("gemini_pick_machine_fail")
    return res


def markdown(r):
    L = [f"# 複製模式全量量產：一致性驗收\n", f"{r['n']} 句；CAM++ 8 選 1 正確率 **{r['id_accuracy']:.3f}**（舊成品 {r['old']['id_accuracy']:.3f}）；間隔 {r['id_margin']:.3f}；CU {r.get('cu_used')}\n",
         "| 聲音 | 句數 | 通過 | needs_review | 通過率 | Gemini 挑選 | 候選／句 | 8 選 1（新／舊） | 對錨點 中位／p10 | 兩兩 中位／p10（舊中位） | F0 p1／中位／p99 | F0 區間 |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for v, d in sorted(r["per_voice"].items()):
        L.append(f"| {v} | {d['lines']} | {d['done']} | {d['needs_review']} | {d['pass_rate']:.3f} | {d['gemini_picks']} | {d['takes_mean']} | {d['id_accuracy']:.3f}／{d['old_id_accuracy']:.3f} | {d['anchor_sim'].get('median')}／{d['anchor_sim'].get('p10')} | {d['pair_diff_line'].get('median')}／{d['pair_diff_line'].get('p10')}（{d['old_pair_median']}） | {d['f0_p1_median_p99']} | {d['f0_range']} |")
    L.append(f"\nneeds_review {r['needs_review']['count']} 句；原因 {r['needs_review']['by_reason']}")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--anchors", required=True)
    ap.add_argument("--lines")
    ap.add_argument("--summary")
    ap.add_argument("--flags")
    ap.add_argument("--report")
    ap.add_argument("--out")
    ap.add_argument("--cu-used")
    a = ap.parse_args()
    rd = lambda p: json.loads(Path(p).read_text(encoding="utf-8")) if p and Path(p).exists() else None  # noqa: E731
    r = accept(a.raw, a.anchors, rd(a.summary), rd(a.flags), rd(a.report), rd(HERE / "voices_clone.json"), float(a.cu_used) if a.cu_used else None)
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        Path(a.out).with_suffix(".md").write_text(markdown(r), encoding="utf-8")
    print(markdown(r))


if __name__ == "__main__":
    main()

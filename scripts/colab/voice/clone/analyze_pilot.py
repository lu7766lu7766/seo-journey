"""複製模式試產的本機分析：一致性（新管線 vs 舊成品）、守門通過率、F0 分佈與建議區間、溫度比較 → analysis.json／analysis.md。

用法：python3 analyze_pilot.py --work <voice-clone-pilot/work/clone_pilot> --out <voice-clone-pilot> [--hardware L4] [--cu-used 0.8]
輸入（work 目錄）：takes.jsonl、embs_new.npz、embs_old.npz、anchors.npz、refs_check.json、report.json。需要 numpy。
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import consistency as C  # noqa: E402

VOICE_LABEL = {"rin_A": "凜", "hare_D": "晴", "mirai_A": "未來", "sensei_A": "千尋", "kuro_A": "翔", "npc_woman_A": "NPC 成年女性（圖書館員）", "npc_girl_A": "NPC 少女（料理社社長）", "npc_boy_A": "NPC 少年（籃球／天文社社長）"}


def load_npz(path):
    z = np.load(path, allow_pickle=False)
    rows = json.loads(str(z["rows"])) if "rows" in z.files else None
    voices = json.loads(str(z["voices"])) if "voices" in z.files else None
    enc = {k: z[k] for k in z.files if k not in ("rows", "voices")}
    return rows, voices, enc


def load_takes(path):
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def pct(n, d):
    return None if not d else round(n / d, 3)


def take_stats(takes):
    """守門通過率、失敗原因、CER、F0、時長；依聲音與溫度分組。"""
    out = {"by_voice": {}, "by_temp": {}}
    for key, field in (("by_voice", "voice"), ("by_temp", "temp")):
        groups = {}
        for t in takes:
            groups.setdefault(str(t[field]), []).append(t)
        for g, ts in groups.items():
            lines = {}
            for t in ts:
                lines.setdefault(t["id"], []).append(t)
            out[key][g] = {"takes": len(ts), "passed": sum(t["passed"] for t in ts), "pass_rate": pct(sum(t["passed"] for t in ts), len(ts)), "lines": len(lines), "lines_with_pass": sum(any(t["passed"] for t in v) for v in lines.values()),
                           "cer_mean": round(float(np.mean([t["cer"] for t in ts])), 4), "cer_zero_rate": pct(sum(t["cer"] == 0 for t in ts), len(ts)), "fails": dict(Counter(f for t in ts for f in t["fails"])),
                           "duration_mean": round(float(np.mean([t["duration_s"] for t in ts])), 2), "f0_median": round(float(np.median([t["f0_median_hz"] for t in ts if t["f0_median_hz"] > 0])), 1) if any(t["f0_median_hz"] > 0 for t in ts) else None}
    return out


def build(work, hardware="", cu_used=None):
    work = Path(work)
    takes = load_takes(work / "takes.jsonl")
    new_rows, _, new_enc = load_npz(work / "embs_new.npz")
    old_rows, _, old_enc = load_npz(work / "embs_old.npz")
    _, av, anc_enc = load_npz(work / "anchors.npz")
    report = json.loads((work / "report.json").read_text(encoding="utf-8")) if (work / "report.json").exists() else {}
    refs_check = json.loads((work / "refs_check.json").read_text(encoding="utf-8")) if (work / "refs_check.json").exists() else {}
    encoders = [n for n in ("campplus", "ecapa", "wavlm") if n in new_enc]
    primary = report.get("primary_encoder") or encoders[0]
    pilot_ids = {r["id"] for r in new_rows}
    # 新 take 的嵌入列與 takes.jsonl 的順序一致（同一個迴圈寫入）；用 (id, cand) 對起來，失敗的 take（評測例外）兩邊都沒有
    tk = {(t["id"], t["cand"]): t for t in takes}
    new_takes = [tk[(r["id"], r["cand"])] for r in new_rows]
    res = {"encoders": encoders, "primary_encoder": primary, "hardware": hardware, "cu_used": cu_used, "report": report, "refs_check": refs_check, "take_stats": take_stats(takes), "consistency": {}, "encoder_strength": {}}
    new_v = [r["voice"] for r in new_rows]
    new_l = [r["id"] for r in new_rows]
    old_v = [r["voice"] for r in old_rows]
    old_l = [r["id"] for r in old_rows]
    old_f0 = [r["f0"] for r in old_rows]
    sel_pilot = [i for i, r in enumerate(old_rows) if r["id"] in pilot_ids]
    passed = [i for i, t in enumerate(new_takes) if t["passed"]]
    for enc in encoders:
        anchors = {v: anc_enc[enc][i] for i, v in enumerate(av)}
        grp = {
            "old_all": C.analyze_group(old_enc[enc], old_v, old_l, anchors, old_f0),
            "old_pilot_lines": C.analyze_group(old_enc[enc][sel_pilot], [old_v[i] for i in sel_pilot], [old_l[i] for i in sel_pilot], anchors, [old_f0[i] for i in sel_pilot]),
            "new_all": C.analyze_group(new_enc[enc], new_v, new_l, anchors, [t["f0_median_hz"] for t in new_takes]),
            "new_passed": C.analyze_group(new_enc[enc][passed], [new_v[i] for i in passed], [new_l[i] for i in passed], anchors, [new_takes[i]["f0_median_hz"] for i in passed]) if passed else None,
        }
        for temp in sorted({t["temp"] for t in new_takes}):
            idx = [i for i, t in enumerate(new_takes) if t["temp"] == temp]
            grp[f"new_temp_{temp}"] = C.analyze_group(new_enc[enc][idx], [new_v[i] for i in idx], [new_l[i] for i in idx], anchors, [new_takes[i]["f0_median_hz"] for i in idx])
        res["consistency"][enc] = grp
        # 編碼器本身夠不夠強：新管線（同一個說話人條件）的 take 能不能被正確歸到自己的聲音（8 選 1）
        res["encoder_strength"][enc] = {"new_id_accuracy": grp["new_all"]["id_accuracy"], "new_id_margin": grp["new_all"]["id_margin"], "old_id_accuracy": grp["old_all"]["id_accuracy"], "old_id_margin": grp["old_all"]["id_margin"]}
    # 門檻與 F0 建議：只用「通過其他守門」的候選（passed）；樣本少的聲音不建議
    sug = {}
    for v in sorted({t["voice"] for t in new_takes}):
        ok = [t for t in new_takes if t["voice"] == v and t["passed"]]
        allv = [t for t in new_takes if t["voice"] == v]
        sims = {enc: [t["sims"].get(enc) for t in ok] for enc in encoders}
        sug[v] = {"n_passed": len(ok), "n_takes": len(allv), "f0_range_suggested": C.suggest_f0([t["f0_median_hz"] for t in ok]), "f0_range_suggested_all_takes": C.suggest_f0([t["f0_median_hz"] for t in allv]),
                  "anchor_sim_min_suggested": {enc: C.suggest_sim_min(sims[enc]) for enc in encoders}}
    res["suggestions"] = sug
    return res


def fmt(x, nd=3):
    return "—" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def markdown(res):
    enc = res["primary_encoder"]
    out = [f"# 複製模式試產：音色一致性（新管線 vs 舊成品）\n", f"主編碼器：**{enc}**（可用：{', '.join(res['encoders'])}）；硬體 {res.get('hardware') or '—'}；CU 用量 {res.get('cu_used')}\n"]
    out.append("## 說話人編碼器強度（8 選 1 辨識自己的聲音）\n\n| 編碼器 | 新管線 take 正確率 | 新管線 間隔 | 舊成品 正確率 | 舊成品 間隔 |\n|---|---|---|---|---|")
    for e, s in res["encoder_strength"].items():
        out.append(f"| {e} | {fmt(s['new_id_accuracy'])} | {fmt(s['new_id_margin'])} | {fmt(s['old_id_accuracy'])} | {fmt(s['old_id_margin'])} |")
    for e in res["encoders"]:
        cons = res["consistency"][e]
        out.append(f"\n## {e}：每個聲音對錨點相似度與兩兩相似度\n\n| 聲音 | 舊 n | 舊 錨點中位 | 舊 錨點 p10 | 舊 兩兩中位 | 舊 兩兩 p10 | 新 n | 新 錨點中位 | 新 錨點 p10 | 新 兩兩中位 | 新 兩兩 p10 | 新 同句候選中位 |\n|---|---|---|---|---|---|---|---|---|---|---|---|")
        for v in sorted(cons["new_all"]["per_voice"]):
            o, n = cons["old_all"]["per_voice"].get(v, {}), cons["new_all"]["per_voice"][v]
            g = lambda d, k, f: (d.get(k) or {}).get(f)  # noqa: E731
            out.append(f"| {v} | {g(o, 'anchor_sim', 'n')} | {fmt(g(o, 'anchor_sim', 'median'))} | {fmt(g(o, 'anchor_sim', 'p10'))} | {fmt(g(o, 'pair_diff_line', 'median'))} | {fmt(g(o, 'pair_diff_line', 'p10'))} | "
                       f"{g(n, 'anchor_sim', 'n')} | {fmt(g(n, 'anchor_sim', 'median'))} | {fmt(g(n, 'anchor_sim', 'p10'))} | {fmt(g(n, 'pair_diff_line', 'median'))} | {fmt(g(n, 'pair_diff_line', 'p10'))} | {fmt(g(n, 'pair_same_line', 'median'))} |")
    out.append("\n## 守門（新管線候選）\n\n| 聲音 | take | 通過 | 通過率 | 有通過候選的句數 | CER 平均 | 失敗原因 | F0 中位 |\n|---|---|---|---|---|---|---|---|")
    for v, s in sorted(res["take_stats"]["by_voice"].items()):
        out.append(f"| {v} | {s['takes']} | {s['passed']} | {fmt(s['pass_rate'])} | {s['lines_with_pass']}／{s['lines']} | {fmt(s['cer_mean'], 4)} | {s['fails']} | {s['f0_median']} |")
    out.append("\n## 取樣溫度\n\n| 溫度 | take | 通過率 | CER 平均 | CER=0 的比例 |\n|---|---|---|---|---|")
    for t, s in sorted(res["take_stats"]["by_temp"].items()):
        out.append(f"| {t} | {s['takes']} | {fmt(s['pass_rate'])} | {fmt(s['cer_mean'], 4)} | {fmt(s['cer_zero_rate'])} |")
    out.append("\n## 建議的 F0 區間與說話人門檻（僅供第二階段參考；樣本少）\n\n| 聲音 | 通過 take | F0 建議（通過者） | " + " | ".join(f"{e} 門檻建議" for e in res["encoders"]) + " |\n|---|---|---|" + "---|" * len(res["encoders"]))
    for v, s in sorted(res["suggestions"].items()):
        out.append(f"| {v} | {s['n_passed']}／{s['n_takes']} | {s['f0_range_suggested']} | " + " | ".join(str(s["anchor_sim_min_suggested"].get(e)) for e in res["encoders"]) + " |")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--hardware", default="")
    ap.add_argument("--cu-used")
    a = ap.parse_args()
    res = build(a.work, a.hardware, float(a.cu_used) if a.cu_used else None)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "analysis.md").write_text(markdown(res), encoding="utf-8")
    print(markdown(res))


if __name__ == "__main__":
    main()

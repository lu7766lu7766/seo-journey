"""參考句 A/B 的本機分析：每個聲音、每個參考版本（arm）的一致性、守門、F0 分佈、吸氣比例 → analysis_ab.json／analysis_ab.md。

@cur 的候選取自第一階段試產（c0＝T0.9、c2＝T0.7，只取 A/B 選句），其餘 arm 取自 ab_clone.py 的輸出。比較的指標：
  * sim_cur：對「現行錨點」（使用者選定的那一個聲音身分）的相似度——越高越像原本選定的聲音；換參考句後這個值會下降，下降多少就是「身分漂移」的量。
  * 兩兩相似度（同聲音、不同句）：越高、p10 越高＝這個參考版本讓整個角色更一致。
  * F0 分佈與 (p90−p10)/中位：音高穩不穩；情緒是否被「鎖」在單一音域要用耳朵聽，這裡只能看分佈寬度。
  * 吸氣：句首偵測到吸氣的比例（裁切前）、裁不乾淨的比例。
  * CER、守門通過率（F0 用 voices_clone.json 的新區間重算，pilot 的 f0_* 失敗不沿用）。
用法：python3 analyze_ab.py --pilot <work/clone_pilot> --ab <work/clone_ab> --out <voice-clone-ab> [--cu-used 0.5]
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import breath  # noqa: E402
import consistency as C  # noqa: E402

ENC = "campplus"


def load_takes(p):
    return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]


def load_embs(p):
    z = np.load(p, allow_pickle=False)
    return json.loads(str(z["rows"])), {k: z[k] for k in z.files if k != "rows"}


def f0_gate(f0, rng, tiny=False):
    if tiny:
        return None
    if f0 <= 0:
        return "f0_none"
    return "f0_low" if f0 < rng[0] else "f0_high" if f0 > rng[1] else None


def collect(pilot, ab, plan, vcfg, enc=ENC):
    """所有 (voice, arm) 的候選紀錄＋嵌入。"""
    import soundfile as sf

    ptakes = {(t["id"], t["cand"]): t for t in load_takes(Path(pilot) / "takes.jsonl")}
    prow, pemb = load_embs(Path(pilot) / "embs_new.npz")
    pidx = {(r["id"], r["cand"]): i for i, r in enumerate(prow)}
    atakes = load_takes(Path(ab) / "takes.jsonl") if (Path(ab) / "takes.jsonl").exists() else []
    arow, aemb = load_embs(Path(ab) / "embs_ab.npz") if atakes else ([], {})
    aidx = {(r["id"], r["arm"], r["cand"]): i for i, r in enumerate(arow)}
    ids = {l["id"]: l for l in plan["lines"]}
    recs = []
    for lid, l in ids.items():
        v = l["voice"]
        rng = vcfg["voices"][v]["f0"]
        for cand, pc in ((0, 0), (1, 2)):  # A/B 的 cand 0＝T0.9（試產 c0）、1＝T0.7（試產 c2）
            t = ptakes.get((lid, pc))
            if t is None:
                continue
            sc, key = lid.split("/")
            w, sr = sf.read(Path(pilot) / "wav" / sc / f"{key}__c{pc}.wav", dtype="float32")
            raw = breath.scan(w, sr)
            fails = [f for f in t["fails"] if not f.startswith("f0_")]
            g = f0_gate(t["f0_median_hz"], rng, tiny=t["nchar"] <= 1)
            if g:
                fails.append(g)
            if raw.get("ok") and raw["lead"]["breath"] and raw["lead"]["cut_s"] is None:
                fails.append("breath")
            recs.append({"voice": v, "arm": f"{v}@cur", "id": lid, "cand": cand, "temp": t["temp"], "f0": t["f0_median_hz"], "cer": t["cer"], "passed": not fails, "fails": fails, "dur": t["duration_s"], "sim_cur": t["sims"].get(enc), "sim_ref": t["sims"].get(enc),
                         "breath_lead": bool(raw.get("ok") and raw["lead"]["breath"]), "breath_run_ms": raw["lead"]["run_ms"] if raw.get("ok") else None, "emb": pemb[enc][pidx[(lid, pc)]]})
    for t in atakes:
        i = aidx.get((t["id"], t["arm"], t["cand"]))
        if i is None:
            continue
        b = t.get("breath") or {}
        lead = b.get("lead") or {}
        recs.append({"voice": t["voice"], "arm": t["arm"], "id": t["id"], "cand": t["cand"], "temp": t["temp"], "f0": t["f0_median_hz"], "cer": t["cer"], "passed": t["passed"], "fails": t["fails"], "dur": t["duration_s"], "sim_cur": t["sims_cur"].get(enc), "sim_ref": t["sims_ref"].get(enc),
                     "breath_lead": bool(lead.get("breath")), "breath_run_ms": lead.get("run_ms"), "breath_left": bool(b.get("breath_left")), "emb": aemb[enc][i]})
    return recs


def arm_stats(rs):
    ok = [r for r in rs if r["passed"]]
    emb = np.stack([r["emb"] for r in rs]) if rs else None
    valid = ~np.isnan(emb).any(axis=1) if emb is not None else None
    pw = C.summ(C.pairwise(emb[valid], np.array([r["id"] for r in rs])[valid])) if rs and valid.sum() > 2 else {"n": 0}
    f0 = np.array([r["f0"] for r in rs if r["f0"] > 0])
    p = np.percentile(f0, [10, 50, 90]) if len(f0) else [0, 0, 0]
    ex = lambda k: sorted({r["id"] for r in rs if r["breath_lead"]}) if k == "ids" else None  # noqa: E731
    return {"n": len(rs), "lines": len({r["id"] for r in rs}), "passed": len(ok), "pass_rate": round(len(ok) / max(1, len(rs)), 3), "lines_with_pass": len({r["id"] for r in ok}),
            "fails": {f: sum(f in r["fails"] for r in rs) for f in sorted({f for r in rs for f in r["fails"]})},
            "cer_mean": round(float(np.mean([r["cer"] for r in rs])), 4) if rs else None, "cer_zero_rate": round(float(np.mean([r["cer"] == 0 for r in rs])), 3) if rs else None,
            "sim_cur": C.summ([r["sim_cur"] for r in rs]), "sim_ref": C.summ([r["sim_ref"] for r in rs]), "pair_diff_line": pw,
            "f0": {"p10": round(float(p[0]), 1), "median": round(float(p[1]), 1), "p90": round(float(p[2]), 1), "spread": round(float((p[2] - p[0]) / p[1]), 3) if p[1] else None, "max": round(float(f0.max()), 1) if len(f0) else None},
            "f0_range_suggested": C.suggest_f0([r["f0"] for r in ok], lo_pct=2, hi_pct=98, margin=0.12, step=5) if len(ok) >= 8 else None,
            "breath_lead_rate": round(float(np.mean([r["breath_lead"] for r in rs])), 3) if rs else None, "breath_left": sum(bool(r.get("breath_left")) for r in rs) + sum("breath" in r["fails"] and r["arm"].endswith("@cur") for r in rs),
            "temp": {str(t): {"n": len([r for r in rs if r["temp"] == t]), "pass_rate": round(float(np.mean([r["passed"] for r in rs if r["temp"] == t])), 3), "sim_cur_median": C.summ([r["sim_cur"] for r in rs if r["temp"] == t]).get("median")} for t in sorted({r["temp"] for r in rs})}}


def build(pilot, ab, cu_used=None):
    plan = json.loads((HERE / "ab_plan.json").read_text(encoding="utf-8"))
    refs = json.loads((HERE / "ab_refs.json").read_text(encoding="utf-8"))["arms"]
    vcfg = json.loads((HERE / "voices_clone.json").read_text(encoding="utf-8"))
    recs = collect(pilot, ab, plan, vcfg)
    rc_p = Path(ab) / "refs_check.json"
    rcheck = json.loads(rc_p.read_text(encoding="utf-8")) if rc_p.exists() else {}
    rep_p = Path(ab) / "report.json"
    rep = json.loads(rep_p.read_text(encoding="utf-8")) if rep_p.exists() else {}
    res = {"cu_used": cu_used, "report": rep, "refs_check": rcheck, "encoder": ENC, "voices": {}}
    # 參考錄音本身有多像現行錨點（身分漂移的基準：同一個聲音設定的不同 take 本來就不是同一個人——這正是舊管線「一個角色很多種聲音」的來源）
    ref_vs_cur = {}
    ap = Path(ab) / "anchors_ab.npz"
    if ap.exists():
        z = np.load(ap, allow_pickle=False)
        names = json.loads(str(z["voices"]))
        for enc in ("campplus", "ecapa", "wavlm"):
            if enc not in z.files:
                continue
            for a in names:
                cur = f"{a.split('@')[0]}@cur"
                if a != cur and cur in names:
                    ref_vs_cur.setdefault(a, {})[enc] = round(float(C.anchor_sims(z[enc][names.index(a)][None, :], z[enc][names.index(cur)])[0]), 3)
    res["ref_vs_cur"] = ref_vs_cur
    for v, arms in plan["arms"].items():
        res["voices"][v] = {"arms": {}}
        for a in arms:
            rs = [r for r in recs if r["arm"] == a]
            if rs:
                s = arm_stats(rs)
                s["label"], s["ref_duration_s"], s["ref_text"] = refs[a]["label"], refs[a]["duration_s"], refs[a]["ref_text"]
                s["ref_check"] = rcheck.get(a)
                s["ref_vs_cur"] = ref_vs_cur.get(a)
                res["voices"][v]["arms"][a] = s
    return res


def fmt(x, nd=3):
    return "—" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def markdown(res):
    out = [f"# 參考句 A/B：每個聲音、每個參考版本的機器指標\n", f"編碼器 {res['encoder']}；CU 用量 {res.get('cu_used')}；{res.get('report', {}).get('gpu')}／{res.get('report', {}).get('precision')}\n",
           "指標說明：sim_cur＝對現行錨點的相似度（身分基準）；兩兩＝同角色不同句的相似度；F0 寬度＝(p90−p10)/中位；吸氣＝句首偵測到吸氣的比例（裁切前）。\n"]
    for v, d in res["voices"].items():
        out.append(f"\n## {v}\n\n| arm | 參考秒數 | 參考本身像現行錨點 | 逐字稿 CER | n | 通過率 | CER 平均 | sim_cur 中位／p10 | 兩兩 中位／p10 | F0 p10／中位／p90 | F0 寬度 | 句首吸氣 | F0 建議區間 |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for a, s in d["arms"].items():
            rc = s.get("ref_check") or {}
            out.append(f"| {a} | {s['ref_duration_s']} | {fmt((s.get('ref_vs_cur') or {}).get(ENC)) if a.split('@')[1] != 'cur' else '—'} | {fmt(rc.get('cer_pinyin'))} | {s['n']} | {fmt(s['pass_rate'])} | {fmt(s['cer_mean'], 4)} | {fmt(s['sim_cur'].get('median'))}／{fmt(s['sim_cur'].get('p10'))} | {fmt(s['pair_diff_line'].get('median'))}／{fmt(s['pair_diff_line'].get('p10'))} | "
                       f"{s['f0']['p10']}／{s['f0']['median']}／{s['f0']['p90']} | {fmt(s['f0']['spread'])} | {fmt(s['breath_lead_rate'], 2)} | {s['f0_range_suggested']} |")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--ab", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cu-used")
    a = ap.parse_args()
    res = build(a.pilot, a.ab, float(a.cu_used) if a.cu_used else None)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis_ab.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / "analysis_ab.md").write_text(markdown(res), encoding="utf-8")
    print(markdown(res))


if __name__ == "__main__":
    main()

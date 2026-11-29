"""把 Gemini 在第一階段試產挑的候選（gemini_picks.json）直接當成這些句子的最終版（參考句沒換的 6 個聲音；mirai_A 與 npc_boy_A 的參考換了，要重新生成，不採用）。

做法：取試產的 wav（c<N>）→ breath.strip 裁句首／句尾吸氣 → 存成 raw/wav/<sceneId>/<key>.wav＋sidecar（status=done、source=gemini-pick:c<N>），之後 finalize_produce.py 照正式流程轉 mp3（−16.7 LUFS、≤ −2 dBTP）。
run_produce_clone.sh 會把這些 id 當成「已完成」（done.json）交給 VM 跳過。
Gemini 是用耳朵挑的，所以不論機器守門過不過都採用；但用新的守門（複製模式的 F0 區間、說話人門檻、拼音 CER、句首縮寫）重算一次，不過的原因記在 sidecar 的 machine_fails，finalize 會列在 review_flags.json 的 gemini_pick_machine_fail，供使用者參考。

用法：python3 adopt_gemini_picks.py --pilot <voice-clone-pilot/work/clone_pilot> --picks <gemini_picks.json> --raw <WORK>/raw [--lines scripts/audio/voice-lines.json]
需要 numpy、soundfile、opencc、pypinyin（與 r3_common 相同）。
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "produce"))
sys.path.insert(0, str(HERE.parent / "r3"))
import breath  # noqa: E402
import produce  # noqa: E402
from emotion import load_map  # noqa: E402
from r3_common import gate, load_json  # noqa: E402

CHANGED_REF = {"mirai_A", "npc_boy_A"}  # 參考句換了：試產候選是用舊錨點生成的，不採用


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", required=True)
    ap.add_argument("--picks", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--lines", default=str(REPO / "scripts/audio/voice-lines.json"))
    a = ap.parse_args()
    pilot, raw = Path(a.pilot), Path(a.raw)
    picks = {k: v for k, v in json.loads(Path(a.picks).read_text(encoding="utf-8")).items() if not k.startswith("_")}
    lines = json.loads(Path(a.lines).read_text(encoding="utf-8"))["lines"]
    cfg = load_json("voices_r3.json")
    smap = json.loads((HERE.parent / "produce" / "speaker_map.json").read_text(encoding="utf-8"))
    ccfg = json.loads((HERE / "voices_clone.json").read_text(encoding="utf-8"))
    items, _ = produce.build_items(lines, cfg, smap, load_map(), [(i, None) for i in picks], "clone", ccfg)
    by = {it["id"]: it for it in items}
    takes = {}
    for l in (pilot / "takes.jsonl").read_text(encoding="utf-8").splitlines():
        t = json.loads(l)
        takes.setdefault(t["id"], {})[t["cand"]] = t
    z = np.load(pilot / "embs_new.npz", allow_pickle=False)
    rows = json.loads(str(z["rows"]))
    idx = {(r["id"], r["cand"]): i for i, r in enumerate(rows)}
    gates = dict(cfg["gates"], anchor_min_dur_s=1.0)
    n, skipped, mfail = 0, [], []
    for lid, c in sorted(picks.items()):
        it = by[lid]
        if it["voice"] in CHANGED_REF:
            skipped.append(lid)
            continue
        k = int(c[1:])
        t = takes[lid][k]
        sc, key = lid.split("/")
        w, sr = sf.read(pilot / "wav" / sc / f"{key}__c{k}.wav", dtype="float32")
        w2, binfo = breath.strip(w, sr)
        m = {x: v for x, v in t.items() if x not in ("sims", "id", "cand", "voice", "temp", "seed", "text_tts", "nchar", "passed", "fails", "penalty", "sample_rate")}
        ok, fails = gate(m, gates, it["gate_voice"], it["nchar"], catchphrase=it["catch"], must_have=it["must"], head_token=it["head_token"])
        if binfo.get("breath_left"):
            ok, fails = False, fails + ["breath"]
        d = raw / "wav" / sc
        d.mkdir(parents=True, exist_ok=True)
        sf.write(d / f"{key}.wav", w2, sr, subtype="PCM_16")
        side = {x: it[x] for x in ("id", "scene", "key", "variant", "speaker", "npc", "voice", "face", "text", "voice_text", "text_tts", "must", "dot_style")}
        side.update({"engine": "clone", "status": "done", "source": f"gemini-pick:{c}", "fails": [], "machine_fails": fails, "attempts": len(takes[lid]),
                     "takes": [{"cand": kk, "temp": tt["temp"], "passed": tt["passed"], "fails": tt["fails"], "cer": tt["cer"], "f0": tt["f0_median_hz"], "dur": tt["duration_s"], "sim": tt["sims"].get("campplus"), "asr": tt["asr_text"], "selected": kk == k} for kk, tt in sorted(takes[lid].items())],
                     "metrics": dict(m, breath={x: binfo.get(x) for x in ("lead", "tail", "breath_left", "mid_noise_ms", "ok")}, anchor_sim_codec=t["sims"].get("campplus")), "sample_rate": sr,
                     "emb_campplus": [round(float(x), 5) for x in z["campplus"][idx[(lid, k)]]]})
        (d / f"{key}.json").write_text(json.dumps(side, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        n += 1
        if fails:
            mfail.append((lid, fails))
    print(f"採用 Gemini 挑選 {n} 句；略過（參考句換了、要重新生成）{len(skipped)} 句；新守門不過 {len(mfail)} 句：{mfail}")


if __name__ == "__main__":
    main()

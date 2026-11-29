"""用 Gemini 聽審報告的標註（breath_labels.json）驗證句首吸氣偵測（breath.py）：對試產 216 個候選逐個偵測，算召回、誤報，並列出每個聲音被偵測到的比例與裁切點。

用法：python3 eval_breath.py --wav <voice-clone-pilot/work/clone_pilot/wav> [--out breath_eval.json]
"""

import argparse
import glob
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import breath  # noqa: E402


def scan_dir(wav_dir):
    res = {}
    for p in sorted(glob.glob(os.path.join(wav_dir, "*", "*__c*.wav"))):
        w, sr = sf.read(p, dtype="float32")
        sc = os.path.basename(os.path.dirname(p))
        key, c = os.path.basename(p)[:-4].rsplit("__", 1)
        res[f"{sc}/{key}__{c}"] = breath.scan(w, sr)
    return res


def evaluate(res, labels, voice_of=None):
    lead = lambda k: bool(res[k].get("ok") and res[k]["lead"]["breath"])  # noqa: E731
    pos = [k for k in labels["pos"] if k in res]
    neg = [k for k in labels["neg"] if k in res]
    tp = [k for k in pos if lead(k)]
    fp = [k for k in neg if lead(k)]
    out = {"labelled_pos": len(pos), "pos_detected": len(tp), "recall": round(len(tp) / max(1, len(pos)), 3), "labelled_neg": len(neg), "neg_flagged": len(fp), "false_positive_rate": round(len(fp) / max(1, len(neg)), 3),
           "missed": {k: res[k]["lead"] for k in pos if k not in tp}, "flagged_neg": {k: res[k]["lead"] for k in fp}, "flagged_total": sum(lead(k) for k in res), "total": len(res),
           "untrimmable_among_flagged": [k for k in res if lead(k) and res[k]["lead"]["cut_s"] is None], "tail_flagged": [k for k in res if res[k].get("ok") and res[k]["tail"]["breath"]]}
    margins = [res[k]["t_voiced_s"] - res[k]["lead"]["cut_s"] for k in res if lead(k) and res[k]["lead"]["cut_s"] is not None]
    out["cut_margin_s"] = {"min": round(min(margins), 3), "median": round(float(np.median(margins)), 3)} if margins else None
    if voice_of:
        by = defaultdict(lambda: [0, 0])
        for k in res:
            by[voice_of(k)][1] += 1
            by[voice_of(k)][0] += lead(k)
        out["flagged_by_voice"] = {v: {"flagged": a, "total": b, "rate": round(a / b, 2)} for v, (a, b) in by.items()}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True)
    ap.add_argument("--out")
    ap.add_argument("--takes", help="takes.jsonl（取聲音名分組用）")
    a = ap.parse_args()
    res = scan_dir(a.wav)
    labels = json.loads((HERE / "breath_labels.json").read_text(encoding="utf-8"))
    voice_of = None
    if a.takes:
        tk = {(t["id"], t["cand"]): t["voice"] for t in map(json.loads, Path(a.takes).read_text(encoding="utf-8").splitlines())}
        voice_of = lambda k: tk[(k.rsplit("__", 1)[0], int(k.rsplit("__c", 1)[1]))]  # noqa: E731
    r = evaluate(res, labels, voice_of)
    if a.out:
        Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in r.items() if k not in ("missed", "flagged_neg")}, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()

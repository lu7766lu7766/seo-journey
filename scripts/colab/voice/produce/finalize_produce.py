"""量產後處理（本機）：把 raw/wav 裡通過守門的 WAV 轉成 MP3、放進 public/audio/voice/<sceneId>/<key>.mp3，並更新 manifest.json。

- 後處理用 postprocess_r4.to_mp3：去頭尾靜音（−45 dB）→ 短句／高峰值句先過溫和壓縮＋軟限幅 → 增益到 −16.7 LUFS（區間 −17.5～−16.0）→ 前後各 12 ms 淡入淡出 →
  單聲道 24 kHz MP3 48 kbps；以編碼後實測為準，true peak 必須 ≤ −2 dBTP，否則降增益重編（第二輪的 −1 dBTP 門檻已收緊）。
- key 以 src/audio/voiceKey.ts 的規則在這裡重算一次（SHA-1 前 12 碼，說話者部分 npc 為 `npc:<名牌>`）驗證，不一致就報錯。
- 第五輪：pins.json 的人工指定音檔（pins/*.mp3）直接採用（轉檔與響度照正式流程）；全部 take 失敗的句子拿「最接近的失敗版（review f1）」頂替並標記 needs_review
  （硬失敗：粵語／非中文／偵測不到音高／過長，或 CER > 0.3 就不用，該句先不配音）；人工複核清單（needs_review／unvoiced／english_warn／tail_la_as_le／pinned）寫進 review_flags.json。
- 可重複執行：已轉過且 WAV 沒更新的 MP3 跳過；manifest 只增補／更新本次處理的條目，其餘保留；--prune 才會移除不在目前 voice-lines.json 內的條目。

用法：python3 finalize_produce.py --raw <WORK>/raw --public <public/audio/voice> [--lines scripts/audio/voice-lines.json] [--force] [--prune]
輸出摘要到 stdout，並寫 <WORK>/finalize_summary.json（--summary 可改路徑）。
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from postprocess_r4 import BAND, TP_MAX, duration, mp3_stats, to_mp3  # noqa: E402,F401


def voice_key(speaker, text, npc_name=None):
    who = f"npc:{npc_name or ''}" if speaker == "npc" else speaker
    return hashlib.sha1(f"{who}\n{text}".encode("utf-8")).hexdigest()[:12]


# 全部 take 失敗的句子，最接近版若屬於這些「硬」失敗就不用（粵語／非中文／偵測不到音高／過長：上線會比沒有語音更糟）；CER 也不能超過 NEEDS_REVIEW_CER_MAX
HARD_FAILS = {"yue", "sv_lang", "f0_none", "long"}
NEEDS_REVIEW_CER_MAX = 0.3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--public", required=True)
    ap.add_argument("--lines", default=str(HERE.parents[3] / "scripts/audio/voice-lines.json"))
    ap.add_argument("--summary")
    ap.add_argument("--flags-out", help="人工複核清單（needs_review／unvoiced／english_warn／tail_la_as_le／pinned）；預設 <WORK>/review_flags.json")
    ap.add_argument("--pins", default=str(HERE / "pins.json"))
    ap.add_argument("--pins-dir", default=str(HERE.parent / "pins"), help="pin 音檔資料夾（舊設計模式的 pin 已封存到 ../archive/，測試用這個參數指過去）")
    ap.add_argument("--no-pins", action="store_true", help="驗證集用：不套用 pins.json")
    ap.add_argument("--no-fallback", action="store_true", help="全部 take 失敗的句子不拿最接近的失敗版頂替（預設會，並標記 needs_review）")
    ap.add_argument("--hardware", default="", help="Colab 實際取得的卡型（driver 傳入）；VM 端的 GPU 名稱與精度另從 report.json 讀")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--prune", action="store_true")
    a = ap.parse_args()
    raw, public = Path(a.raw), Path(a.public)
    public.mkdir(parents=True, exist_ok=True)
    manifest_path = public / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    lines = {f"{l['sceneId']}/{l['key']}": l for l in json.loads(Path(a.lines).read_text(encoding="utf-8"))["lines"]}
    cache_path = raw.parent / "mp3_stats.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    pins = {}
    if not a.no_pins and Path(a.pins).exists():
        pins = {k: v for k, v in json.loads(Path(a.pins).read_text(encoding="utf-8")).items() if not k.startswith("_")}
    pin_dir = Path(a.pins_dir)

    done, converted, skipped, key_errors, stale_audio = 0, 0, 0, [], []
    sidecars = {}  # id → sidecar（通過的）
    for side in sorted((raw / "wav").glob("*/*.json")):
        meta = json.loads(side.read_text(encoding="utf-8"))
        lid = meta["id"]
        wav = side.with_suffix(".wav")
        if not wav.exists() or meta.get("status") not in ("done", "needs_review"):  # needs_review：複製管線全部候選都沒過守門，但 produce_clone.py 已把最接近的完整品質 wav 存成正式檔（不是 64 kbps 的 review mp3）
            continue
        if lid in pins:
            continue  # 人工指定版本優先
        ln = lines.get(lid.split("@")[0])  # "<id>@<variant>"：A/B 對照用的聲音描述變體（只轉 MP3、不進 manifest）
        if ln is None:
            stale_audio.append(lid)  # 劇本已改、這句不存在了
            continue
        k = voice_key(ln["speaker"], ln["text"], ln.get("name"))
        if k != ln["key"] or lid.split("@")[0] != f"{ln['sceneId']}/{k}":
            key_errors.append({"id": lid, "expected": k, "got": ln["key"]})
            continue
        dst = public / meta["scene"] / f"{meta['key']}.mp3"
        dst.parent.mkdir(parents=True, exist_ok=True)
        done += 1
        if dst.exists() and not a.force and dst.stat().st_mtime >= wav.stat().st_mtime and cache.get(lid, {}).get("pp") == 4 and not cache[lid].get("source"):  # pp=4：舊版（第二輪）後處理的快取不算，會重轉
            skipped += 1
            st = cache[lid]
        else:
            st = to_mp3(wav, dst)
            cache[lid] = st
            converted += 1
        sidecars[lid] = meta
        if "@" in lid:
            continue
        manifest[lid] = {"src": f"/audio/voice/{meta['scene']}/{meta['key']}.mp3", "duration": st["duration_s"]}

    def convert_other(lid, src, source_tag):
        """pin／失敗版頂替：來源是 mp3，後處理照正式流程（去靜音、響度、淡入淡出）。"""
        nonlocal converted, skipped
        scene, key = lid.split("/")
        dst = public / scene / f"{key}.mp3"
        dst.parent.mkdir(parents=True, exist_ok=True)
        c = cache.get(lid, {})
        if dst.exists() and not a.force and dst.stat().st_mtime >= Path(src).stat().st_mtime and c.get("pp") == 4 and c.get("source") == source_tag:
            skipped += 1
            return c
        st = to_mp3(Path(src), dst)
        st["source"] = source_tag
        cache[lid] = st
        converted += 1
        return st

    # ---- pins
    pinned = []
    for lid, pin in sorted(pins.items()):
        ln = lines.get(lid)
        if ln is None:
            stale_audio.append(lid)
            continue
        k = voice_key(ln["speaker"], ln["text"], ln.get("name"))
        if k != ln["key"]:
            key_errors.append({"id": lid, "expected": k, "got": ln["key"]})
            continue
        src = pin_dir / pin["file"]
        if not src.exists() or src.stat().st_size >= 200_000:
            key_errors.append({"id": lid, "expected": "pin 檔存在且 < 200KB", "got": str(src)})
            continue
        st = convert_other(lid, src, f"pin:{pin['file']}")
        scene, key = lid.split("/")
        manifest[lid] = {"src": f"/audio/voice/{scene}/{key}.mp3", "duration": st["duration_s"]}
        pinned.append({"id": lid, "who": pin.get("who"), "text": ln["voiceText"], "file": pin["file"]})

    needs_review, unvoiced = [], []
    for lid, meta in sorted(sidecars.items()):  # 複製管線的 needs_review（最佳失敗 take 已是正式檔）
        if meta.get("status") == "needs_review" and "@" not in lid:
            m = meta["metrics"]
            needs_review.append({"id": lid, "who": meta.get("npc") or meta["speaker"], "text": meta["voice_text"], "attempts": meta.get("attempts"), "voice": meta.get("voice"), "fails": meta.get("fails") or m.get("fails"), "cer": m.get("cer"), "f0": m.get("f0_median_hz"),
                                 "asr": m.get("asr_text"), "review_file": None, "hard": bool(set(meta.get("fails") or []) & HARD_FAILS)})
    picks_fail = [{"id": lid, "who": meta.get("npc") or meta["speaker"], "text": meta["voice_text"], "machine_fails": meta["machine_fails"]} for lid, meta in sorted(sidecars.items()) if meta.get("machine_fails")]  # Gemini 人耳挑選但機器守門不過的（已採用，列出供參考）

    # ---- 全部 take 失敗：有保留失敗版就用最接近的（f1），標記 needs_review；沒有（或屬於硬失敗）就先不配音
    for fside in sorted((raw / "failed").glob("*/*.json")):
        fm = json.loads(fside.read_text(encoding="utf-8"))
        lid = fm["id"]
        if "@" in lid or lid in pins or lid in sidecars:  # 變體、人工指定、或之後續跑已經通過的，不需要頂替
            continue
        ln = lines.get(lid)
        if ln is None:
            continue
        rv = raw / "review" / fm["scene"] / f"{fm['key']}.json"
        kept = json.loads(rv.read_text(encoding="utf-8")).get("kept", []) if rv.exists() else []
        best = kept[0] if kept else None
        reason = None
        if a.no_fallback:
            reason = "--no-fallback"
        elif best is None or not (raw / "review" / fm["scene"] / best["file"]).exists():
            reason = "沒有保留的失敗版"
        elif set(best["fails"]) & HARD_FAILS:
            reason = f"最接近的失敗版屬於硬失敗：{'、'.join(sorted(set(best['fails']) & HARD_FAILS))}"
        elif best["cer"] > NEEDS_REVIEW_CER_MAX:
            reason = f"最接近的失敗版 CER {best['cer']:.2f} > {NEEDS_REVIEW_CER_MAX}"
        base = {"id": lid, "who": ln.get("name") or ln["speaker"], "text": ln["voiceText"], "attempts": fm.get("attempts"), "voice": fm.get("voice")}
        if reason:
            if lid in manifest:  # 先前版本頂替過的舊檔：現在不再採用
                del manifest[lid]
                try:
                    (public / fm["scene"] / f"{fm['key']}.mp3").unlink()
                except FileNotFoundError:
                    pass
            unvoiced.append({**base, "reason": reason, "best_fails": best["fails"] if best else None, "best_asr": best["asr_text"] if best else None})
            continue
        st = convert_other(lid, raw / "review" / fm["scene"] / best["file"], f"review:{best['file']}")
        manifest[lid] = {"src": f"/audio/voice/{fm['scene']}/{fm['key']}.mp3", "duration": st["duration_s"]}
        needs_review.append({**base, "fails": best["fails"], "cer": best["cer"], "f0": best["f0"], "asr": best["asr_text"], "review_file": best["file"]})

    pruned = []
    if a.prune:
        for k in list(manifest):
            if k not in lines:
                pruned.append(k)
                del manifest[k]
    manifest_path.write_text(json.dumps(dict(sorted(manifest.items())), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- 人工複核旗標（通過的 take 帶的 english_warn／tail_la_as_le）與各角色統計
    english_warn, tail_la = [], []
    by_who = {}
    takes_total = 0
    for lid, ln in lines.items():
        who = ln.get("name") or ln["speaker"]
        b = by_who.setdefault(who, {"lines": 0, "passed": 0, "pinned": 0, "needs_review": 0, "unvoiced": 0, "pending": 0})
        b["lines"] += 1
        if lid in pins and lid in manifest:
            b["pinned"] += 1
        elif lid in sidecars and sidecars[lid].get("status") != "needs_review":
            b["passed"] += 1
        elif any(x["id"] == lid for x in needs_review):
            b["needs_review"] += 1
        elif any(x["id"] == lid for x in unvoiced):
            b["unvoiced"] += 1
        else:
            b["pending"] += 1
    for lid, meta in sidecars.items():
        takes_total += meta.get("attempts", 0)
        if "@" in lid:
            continue
        m = meta["metrics"]
        who = meta.get("npc") or meta["speaker"]
        if m.get("english_warn"):
            english_warn.append({"id": lid, "who": who, "text": meta["voice_text"], "warn": m["english_warn"], "asr": m["asr_text"]})
        if m.get("tail_la_as_le"):
            tail_la.append({"id": lid, "who": who, "text": meta["voice_text"], "asr": m["asr_text"]})
    for fside in (raw / "failed").glob("*/*.json"):
        fm = json.loads(fside.read_text(encoding="utf-8"))
        if "@" not in fm["id"] and fm["id"] not in sidecars:
            takes_total += fm.get("attempts", 0)
    flags_path = Path(a.flags_out or raw.parent / "review_flags.json")
    flags = {"needs_review": needs_review, "gemini_pick_machine_fail": picks_fail, "unvoiced": unvoiced, "english_warn": english_warn, "tail_la_as_le": tail_la, "pinned": pinned}
    flags_path.write_text(json.dumps(flags, ensure_ascii=False, indent=1), encoding="utf-8")

    rep_path = raw.parent / "report.json"
    rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.exists() else {}
    mine = [cache[i] for i in cache if i in manifest]
    size = sum((public / i.split("/")[0] / f"{i.split('/')[1]}.mp3").stat().st_size for i in manifest if (public / i.split("/")[0] / f"{i.split('/')[1]}.mp3").exists())
    keys_ok = sum(1 for lid, ln in lines.items() if voice_key(ln["speaker"], ln["text"], ln.get("name")) == ln["key"] and lid == f"{ln['sceneId']}/{ln['key']}")
    counts = {"passed": len([i for i in sidecars if "@" not in i and sidecars[i].get("status") != "needs_review"]), "pinned": len(pinned), "needs_review": len(needs_review), "unvoiced": len(unvoiced)}
    counts["pending"] = len(lines) - sum(counts.values())
    summary = {
        "mp3_total": len(manifest), "this_run_converted": converted, "this_run_skipped": skipped, "total_mb": round(size / 1e6, 2), "total_duration_s": round(sum(m["duration"] for m in manifest.values()), 1),
        "lufs_min": min((m["lufs"] for m in mine), default=None), "lufs_max": max((m["lufs"] for m in mine), default=None), "true_peak_max_dbtp": max((m["true_peak_dbtp"] for m in mine), default=None),
        "compressed": sum(1 for m in mine if m.get("compress")), "out_of_range": [i for i in cache if i in manifest and not (BAND[0] <= cache[i]["lufs"] <= BAND[1] and cache[i]["true_peak_dbtp"] <= TP_MAX)], "key_errors": key_errors, "stale_audio": stale_audio, "pruned": pruned,
        "gpu": a.hardware or None, "gpu_name": rep.get("gpu"), "precision": rep.get("precision"), "fp32_fallback": rep.get("fp32_fallback"), "batch": rep.get("batch"),
        "lines_in_script": len(lines), "lines_with_voice": sum(1 for i in lines if i in manifest), "keys_verified": f"{keys_ok}/{len(lines)}",
        "counts": counts, "takes_total": takes_total, "takes_per_line": round(takes_total / max(1, counts["passed"] + counts["needs_review"] + counts["unvoiced"]), 2),
        "english_warn": len(english_warn), "tail_la_as_le": len(tail_la), "by_speaker": by_who, "flags_file": str(flags_path),
    }
    Path(a.summary or raw.parent / "finalize_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if key_errors:
        sys.exit(1)


if __name__ == "__main__":
    main()

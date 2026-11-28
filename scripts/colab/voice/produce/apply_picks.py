"""把人耳挑選的候選版寫進遊戲（第六輪補抽的套用腳本）。

輸入 picks.json：{"<sceneId>/<key>": "c2", "<sceneId>/<key>": "keep", ...}
  * "cN"   選中第 N 個候選（試聽頁上的編號）
  * "keep" 保留現行上線的版本（不動音檔與 pins，只在 review_flags.json 記一筆）

對每個 cN：
  1. 候選的 128 kbps 來源檔（cand/_src/<scene>/<key>__cN.mp3，< 200KB）→ 複製成 pin：scripts/colab/voice/pins/<scene>__<key>.mp3，
     並在 produce/pins.json 寫一筆（之後重跑量產時 produce.py 不再生成這句、finalize_produce.py 直接採用這個 pin）
  2. 用量產的 postprocess_r4.to_mp3（去靜音、−16.7 LUFS、TP ≤ −2 dBTP、48 kbps、淡入淡出）把來源檔轉成 public/audio/voice/<scene>/<key>.mp3 ——
     與試聽頁上聽到的候選是同一個函式、同一個輸入，所以聽到的就是上線的
  3. 更新 public/audio/voice/manifest.json（格式不變：{"src": "/audio/voice/<scene>/<key>.mp3", "duration": 秒}）
  4. 更新 produce/review_flags.json：該句在 needs_review／english_warn／tail_la_as_le 的條目加 status（resolved_r6／kept_r6）與 r6_pick，並加進 pinned

安全：先驗證全部（id 與 key、候選檔存在、pin < 200KB、轉出的成品響度在 −17.5～−16.0 LUFS 且 TP ≤ −2 dBTP）、全部轉進暫存資料夾成功，才一次寫入；任何錯誤 → 結束碼 2、什麼都不寫。
--dry-run 做完整驗證與轉檔（在暫存資料夾）並列出變更，但不寫入 repo。

用法：python3 apply_picks.py --picks picks.json [--cand /tmp/seo-journey-audio/voice-r6/cand | /tmp/seo-journey-audio/voice-r7/cand] [--dry-run]
      第七輪（festival 三句句首 SEO）的候選清單格式與第六輪相同（另有 round=7、trim、head_asr、raw_file 欄位），只要 --cand 指到 voice-r7/cand 即可；pin 說明與 review_flags 狀態依清單的 round 寫成 r7。
      其餘路徑預設指向 repo（public/audio/voice、scripts/colab/voice/pins、produce/pins.json、produce/review_flags.json、scripts/audio/voice-lines.json）；單元測試用 --public 等參數指到暫存資料夾。
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
from finalize_produce import voice_key  # noqa: E402
from postprocess_r4 import BAND, TP_MAX, to_mp3  # noqa: E402

PIN_MAX_BYTES = 200_000
FLAG_LISTS = ("needs_review", "english_warn", "tail_la_as_le")
ROUND_CN = {6: "六", 7: "七"}


def load_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def write_text_atomic(p, text):
    p = Path(p)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def dump_pins(d):
    """pins.json 是手排的：一筆一行（與現有檔案逐字節相同，diff 只會多出新增的條目）。"""
    return "{\n" + ",\n".join(f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in d.items()) + "\n}\n"


def validate(picks, a, lines, tmp):
    """回傳 (errors, warnings, steps)。steps 的 mp3 已轉進 tmp（成品）。"""
    errors, warnings, steps = [], [], []
    cand_root = Path(a.cand)
    if not isinstance(picks, dict) or not picks:
        return ["picks.json 必須是非空的 {id: 'cN'|'keep'} 物件"], [], []
    for lid, pick in sorted(picks.items()):
        ln = lines.get(lid)
        if ln is None:
            errors.append(f"{lid}：不在 voice-lines.json")
            continue
        k = voice_key(ln["speaker"], ln["text"], ln.get("name"))
        if k != ln["key"] or lid != f"{ln['sceneId']}/{k}":
            errors.append(f"{lid}：key 與 voiceKey 規則不一致（劇本改過？）")
            continue
        if pick == "keep":
            sp = cand_root / lid.split("/")[0] / f"{lid.split('/')[1]}.json"
            rnd = load_json(sp).get("round", 6) if sp.exists() else 6  # keep 的輪次：候選清單有就用它的，否則第六輪
            steps.append({"id": lid, "pick": "keep", "ln": ln, "round": rnd})
            continue
        if not (isinstance(pick, str) and pick[:1] == "c" and pick[1:].isdigit()):
            errors.append(f"{lid}：值必須是 'cN' 或 'keep'，不是 {pick!r}")
            continue
        sc, key = lid.split("/")
        side_p = cand_root / sc / f"{key}.json"
        if not side_p.exists():
            errors.append(f"{lid}：找不到候選清單 {side_p}")
            continue
        side = load_json(side_p)
        cand = next((c for c in side["candidates"] if c["cand"] == pick), None)
        if cand is None:
            errors.append(f"{lid}：沒有候選 {pick}（有 {[c['cand'] for c in side['candidates']]}）")
            continue
        src = cand_root / cand["src_file"]
        if not src.exists():
            errors.append(f"{lid}/{pick}：來源檔 {src} 不存在")
            continue
        if src.stat().st_size >= PIN_MAX_BYTES:
            errors.append(f"{lid}/{pick}：pin 來源檔 {src.stat().st_size} bytes ≥ {PIN_MAX_BYTES}")
            continue
        if not cand["passed"]:
            warnings.append(f"{lid}/{pick}：這個候選是補位的失敗版（守門未過：{'、'.join(cand['fails'])}）")
        out = tmp / sc / f"{key}.mp3"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            st = to_mp3(src, out)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{lid}/{pick}：轉檔失敗：{e}")
            continue
        if not (BAND[0] <= st["lufs"] <= BAND[1] and st["true_peak_dbtp"] <= TP_MAX):
            errors.append(f"{lid}/{pick}：成品響度 {st['lufs']} LUFS／TP {st['true_peak_dbtp']} dBTP 不在區間")
            continue
        steps.append({"id": lid, "pick": pick, "ln": ln, "cand": cand, "src": src, "out": out, "stats": st, "scene": sc, "key": key, "round": side.get("round", 6)})
    return errors, warnings, steps


def update_flags(flags, steps, pins_file_of):
    """回傳新的 flags（不改傳入物件）。"""
    f = json.loads(json.dumps(flags))
    for s in steps:
        lid, pick, rnd = s["id"], s["pick"], s.get("round", 6)
        status = f"kept_r{rnd}" if pick == "keep" else f"resolved_r{rnd}"
        for kind in FLAG_LISTS:
            for ent in f.get(kind, []):
                if ent["id"] == lid and not (pick == "keep" and str(ent.get("status", "")).startswith("resolved_r")):  # 已經換版的句子，之後選 keep 不覆寫成 kept（現行版已經是換過的）
                    ent["status"] = status
                    ent[f"r{rnd}_pick"] = pick
        if pick != "keep":
            ln = s["ln"]
            pinned = [x for x in f.get("pinned", []) if x["id"] != lid]
            pinned.append({"id": lid, "who": ln.get("name") or ln["speaker"], "text": ln["voiceText"], "file": pins_file_of[lid]})
            f["pinned"] = pinned
    return f


def main(argv=None):
    ap = argparse.ArgumentParser(description="套用 picks.json（第六輪補抽）")
    ap.add_argument("--picks", required=True)
    ap.add_argument("--cand", default="/tmp/seo-journey-audio/voice-r6/cand", help="候選目錄（含 <scene>/<key>.json 與 _src/）；第七輪用 /tmp/seo-journey-audio/voice-r7/cand。候選清單的 round 欄位決定 pin 的說明與 review_flags 的 status（resolved_r6／resolved_r7）")
    ap.add_argument("--public", default=str(REPO / "public/audio/voice"))
    ap.add_argument("--pins-dir", default=str(HERE.parent / "pins"))
    ap.add_argument("--pins-json", default=str(HERE / "pins.json"))
    ap.add_argument("--flags", default=str(HERE / "review_flags.json"))
    ap.add_argument("--lines", default=str(REPO / "scripts/audio/voice-lines.json"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    picks = load_json(a.picks)
    lines = {f"{l['sceneId']}/{l['key']}": l for l in load_json(a.lines)["lines"]}
    public, pins_dir = Path(a.public), Path(a.pins_dir)
    manifest = load_json(public / "manifest.json")
    pins = load_json(a.pins_json)
    flags = load_json(a.flags) if Path(a.flags).exists() else {}
    tmp_ctx = tempfile.TemporaryDirectory(prefix="apply-picks-")
    tmp = Path(tmp_ctx.name)
    errors, warnings, steps = validate(picks, a, lines, tmp)
    for lid in picks:
        if picks[lid] != "keep" and lid not in manifest and lid in lines:
            warnings.append(f"{lid}：現行 manifest 沒有這句（會新增）")
    if errors:
        print("驗證失敗，沒有寫入任何檔案：")
        for e in errors:
            print("  ✗", e)
        tmp_ctx.cleanup()
        return 2
    for w in warnings:
        print("  ！", w)
    pins_file_of = {s["id"]: f"{s['scene']}__{s['key']}.mp3" for s in steps if s["pick"] != "keep"}
    new_manifest, new_pins = dict(manifest), dict(pins)
    rows = []
    for s in steps:
        lid = s["id"]
        if s["pick"] == "keep":
            rows.append((lid, "keep", "保留現行", manifest.get(lid, {}).get("duration"), None, None))
            continue
        c, st = s["cand"], s["stats"]
        new_manifest[lid] = {"src": f"/audio/voice/{s['scene']}/{s['key']}.mp3", "duration": st["duration_s"]}
        new_pins[lid] = {"file": pins_file_of[lid], "who": s["ln"].get("name") or s["ln"]["speaker"], "text": s["ln"]["voiceText"], "reason": f"第{ROUND_CN.get(s['round'], s['round'])}輪補抽：Gemini 實聽挑選 {s['pick']}（方案 {c['scheme']}；ASR「{c['asr_text']}」）",
                         "source": f"voice-r{s['round']}/cand/_src/{s['scene']}/{s['key']}__{s['pick']}.mp3", "round": s["round"], "scheme": c["scheme"]}
        rows.append((lid, s["pick"], c["scheme"], manifest.get(lid, {}).get("duration"), st["duration_s"], f"{st['lufs']} LUFS／{st['true_peak_dbtp']} dBTP"))
    new_flags = update_flags(flags, steps, pins_file_of) if flags else flags
    print(f"{'DRY-RUN：' if a.dry_run else ''}{len(steps)} 句（換版 {sum(1 for r in rows if r[1] != 'keep')}、保留 {sum(1 for r in rows if r[1] == 'keep')}）")
    for lid, pick, scheme, old, new, loud in rows:
        print(f"  {lid:34s} {pick:5s} {scheme:8s} 時長 {old} → {new if new is not None else '—'}  {loud or ''}")
    if a.dry_run:
        print("DRY-RUN 完成：驗證與轉檔都成功，沒有寫入 repo。")
        tmp_ctx.cleanup()
        return 0
    # ---- 一次寫入（轉檔都已成功）
    pins_dir.mkdir(parents=True, exist_ok=True)
    for s in steps:
        if s["pick"] == "keep":
            continue
        shutil.copyfile(s["src"], pins_dir / pins_file_of[s["id"]])
        dst = public / s["scene"] / f"{s['key']}.mp3"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(s["out"], dst)
    write_text_atomic(public / "manifest.json", json.dumps(dict(sorted(new_manifest.items())), ensure_ascii=False, indent=2) + "\n")  # 格式與 finalize_produce.py 相同
    write_text_atomic(a.pins_json, dump_pins(new_pins))
    if flags:
        write_text_atomic(a.flags, json.dumps(new_flags, ensure_ascii=False, indent=1))  # 與 finalize_produce.py 相同（無結尾換行）
    tmp_ctx.cleanup()
    print("已套用：音檔、manifest.json、pins/、pins.json、review_flags.json 都已更新。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

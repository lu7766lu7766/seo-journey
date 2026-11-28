"""第七輪（Colab VM 端）：festival 三句凜的句首「SEO」——比較 5 種送字方案，每句每方案生成到 3 個「通過全部守門＋句首縮寫守門」的候選。

輸入（/content）：r7_plan.json、voices_r3.json、asr_equiv.json、r3_common.py、lead_trim.py、produce_r6.py（沿用 Slot／時長計算／寫檔）、anchors/rin_A.mp3；選用 STOP
輸出（/content/r7_out）：
  cand_wav/<sceneId>/<key>__<方案>__tNN.wav ＋ .json      句首縮寫 ASR 通過（head_ok）的 take；裁切方案的 wav 是「裁切後」，裁切前的原檔是 …__tNN_raw.wav
  packs/pack_NNNNN.tar、progress.json、report.json（每個方案的 ASR 成功率）、takes.jsonl（每個 take 的指標：轉寫、句首判定、裁切資訊）

每個 take 的流程：
  1. 生成（送字 = prep_text(src, 縮寫樣式)；裁切方案的 src 已含前綴「本次的，」／「嗯，」）。
  2. 裁切方案：lead_trim.trim_prefix → 切點落在前綴後的逗號停頓（靜音）正中央；找不到合格的靜音間隙 = 淘汰（trim）。
     被裁掉的前綴段另做 ASR，含拉丁字母 = 切到了 S 的起音（head_leak）= 淘汰。
  3. 對（裁切後的）音檔做第六輪全部守門（語種、雜訊、拼音 CER、英文邊界、F0、說話人、時長）＋句首縮寫守門：
     Paraformer 轉寫正規化後必須以 SEO 開頭；開頭是四欧／思欧／四字欧／CO／ICU／SU 一律擋（lead_trim.head_check）。
  4. 方案層級：一個方案試滿 prune_after_rounds 輪（每輪每句 3 個 take）仍沒有任何 take 的句首 ASR 通過 → 放棄該方案（預算 0.5 CU）。

環境變數：R7_MAX_MIN（生成階段上限分鐘，預設 9）、R7_BATCH、R7_SALT、R7_OUT、R7_STOP、
  R7_SCHEMES（只跑這些方案，逗號分隔，例如 pre,um；預設全部）、R7_TAKE_OFFSET（take 編號加上這個數，續跑同一個方案時避免和上一次的檔名衝突）
"""

import json
import os
import re
import sys
import tarfile
import time
import traceback
from collections import Counter

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ("/content", HERE, os.path.join(HERE, "..", "r3")):
    if d not in sys.path and os.path.isdir(d):
        sys.path.insert(0, d)
from lead_trim import head_check, trim_prefix  # noqa: E402
from produce_r6 import Slot, trim_duration, write_json  # noqa: E402
from r3_common import TTS, Evaluator, build_instruct, chunks, dur_cap, gate, load_json, log, norm_text, penalty, pick_batch, prep_text  # noqa: E402

OUT = os.environ.get("R7_OUT", "/content/r7_out")
MAX_MIN = float(os.environ.get("R7_MAX_MIN", "9"))
SALT = int(os.environ.get("R7_SALT", str(int(time.time()) % 100000)))
TAKE_OFFSET = int(os.environ.get("R7_TAKE_OFFSET", "0"))
BASE_SEED = 20261207
STOP_FILE = os.environ.get("R7_STOP", "/content/STOP")
KEEP_HEAD_OK = 6  # 每句每方案最多保留幾個「句首 ASR 通過」的 take（含其他守門沒過的）


def fresh_stats():
    return {"takes": 0, "head_ok": 0, "trim_fail": 0, "head_leak": 0, "head_blocked": 0, "head_miss": 0, "passed": 0, "errors": 0}  # errors：評測前後的例外（不計入 takes）


def run(plan, cfg, tts, ev, out, batch_n, max_min=MAX_MIN, stop_file=STOP_FILE, clock=time.time):
    """主迴圈（tts／ev 可換成假物件做本機測試）。回傳 report。"""
    gates = cfg["gates"]
    voices = {v["id"]: v for v in cfg["voices"]}
    accent = cfg["accent"]
    dot_style = plan.get("dot_style", cfg.get("dot_style", "dot"))
    token = plan.get("token", "SEO")
    os.makedirs(f"{out}/cand_wav", exist_ok=True)
    os.makedirs(f"{out}/packs", exist_ok=True)
    slots = [Slot(l, s) for l in plan["lines"] for s in l["schemes"]]
    for s in slots:
        s.must, s.head_ok_n, s.saved = [], 0, 0
    sch_ids = [s["id"] for s in plan["lines"][0]["schemes"]]
    stats = {sid: fresh_stats() for sid in sch_ids}
    asr_log = {sid: [] for sid in sch_ids}
    pruned = set()
    t0 = clock()
    prog = {"phase": "generating", "round": 0, "takes": 0, "passed": 0, "want": sum(s.want for s in slots), "style": None, "packs": [], "started": t0, "updated": t0, "finished": False, "error": None, "gen_s": 0.0, "eval_s": 0.0}
    state = {"new_files": [], "pack_n": 0, "takes_log": open(f"{out}/takes.jsonl", "a", encoding="utf-8")}

    def save(s, tk):
        sc, key = s.line["id"].split("/")
        d = f"{out}/cand_wav/{sc}"
        os.makedirs(d, exist_ok=True)
        base = f"{key}__{s.scheme['id']}__t{tk['take']:02d}"
        sf.write(f"{d}/{base}.wav", tk["wav"], tk["sr"])
        files = [f"cand_wav/{sc}/{base}.wav", f"cand_wav/{sc}/{base}.json"]
        if tk.get("raw") is not None:
            sf.write(f"{d}/{base}_raw.wav", tk["raw"], tk["sr"])
            files.append(f"cand_wav/{sc}/{base}_raw.wav")
        meta = {k: v for k, v in tk.items() if k not in ("wav", "raw", "_emb")}
        meta.update({"id": s.line["id"], "scheme": s.scheme["id"], "kind": s.line["kind"], "voice": s.line["voice"], "text": s.line["text"], "voice_text": s.line["voice_text"], "dur_max": s.line["dur_max"], "has_raw": tk.get("raw") is not None})
        write_json(f"{d}/{base}.json", meta)
        state["new_files"] += files
        s.saved += 1

    def evaluate(s, wav, sr, seed, emo):
        line, sch = s.line, s.scheme
        text_tts = prep_text(sch["src"], dot_style, sch.get("acro"))
        ref_tts = prep_text(sch["ref"], dot_style, "comma")
        nchar = len(norm_text(ref_tts))
        s.tries += 1
        tk = {"take": s.tries + TAKE_OFFSET, "scheme": sch["id"], "seed": seed, "text_tts": text_tts, "ref_tts": ref_tts, "emotion": emo, "tier": 1, "style": sch.get("acro"), "sr": sr, "raw": None, "trim": None, "head_asr": None, "metrics": None, "head": None, "passed": False, "fails": [], "penalty": 0.0,
              "trim_s": None, "raw_dur_s": round(len(wav) / sr, 3), "wav": wav}
        fails = []
        use = wav
        if sch["trim"]:
            tw, info = trim_prefix(wav, sr)
            tk["trim"] = info
            if tw is None:
                fails.append("trim")
            else:
                use, tk["raw"] = tw, wav
                head_asr = ev.transcribe(ev.to16k(wav[: int(round(info["cut_s"] * sr))], sr))[0]  # Evaluator.to16k(wav, sr) 是 staticmethod：第一次上 Colab 漏傳 sr，pre／um 兩個方案全部例外
                tk["head_asr"] = head_asr
                if re.search(r"[A-Za-z]", head_asr):
                    fails.append("head_leak")  # 被裁掉的前綴段聽得到字母 → 切到了 S 的起音
        tk["wav"] = use
        if "trim" not in fails:
            t1 = clock()
            m = ev.measure(use, sr, ref_tts, line["voice"], lead_ignore=False)
            prog["eval_s"] += clock() - t1
            hyp_n = m.pop("_hyp_norm", None) or norm_text(m["asr_text"])
            m.pop("_emb", None)
            gv = dict(voices[line["voice"]])
            gv["f0"] = line["f0"]
            _, gf = gate(m, gates, gv, nchar, catchphrase=False, must_have=())
            fails += gf
            ok, why = head_check(hyp_n, plan.get("token", "SEO"))
            tk["head"] = why
            if not ok:
                fails.append("head_" + why)
            trim = trim_duration(use, sr)
            tk["trim_s"] = round(trim, 3)
            if trim > line["dur_max"]:
                fails.append("dur_guard")
            tk["metrics"] = m
            tk["penalty"] = round(penalty(m, [f for f in fails if not f.startswith("head") and f not in ("dur_guard", "trim")]) + (30 if "dur_guard" in fails else 0), 2)
        else:
            tk["head"] = "trim_fail"
        tk["fails"] = fails
        tk["passed"] = not fails
        return tk

    def add_take(s, tk):
        st = stats[s.scheme["id"]]
        st["takes"] += 1
        st["trim_fail"] += "trim" in tk["fails"]
        st["head_leak"] += "head_leak" in tk["fails"]
        st["head_blocked"] += tk["head"] == "blocked"
        st["head_miss"] += tk["head"] == "miss"
        head_ok = tk["head"] == "ok" and "head_leak" not in tk["fails"]
        st["head_ok"] += head_ok
        st["passed"] += tk["passed"]
        asr_log[s.scheme["id"]].append({"id": s.line["id"], "take": tk["take"], "asr": (tk["metrics"] or {}).get("asr_text"), "head": tk["head"], "head_asr": tk["head_asr"], "passed": tk["passed"], "fails": tk["fails"], "cut_s": (tk["trim"] or {}).get("cut_s")})
        state["takes_log"].write(json.dumps({k: v for k, v in tk.items() if k not in ("wav", "raw")} | {"slot": s.id}, ensure_ascii=False, default=str) + "\n")
        state["takes_log"].flush()
        if tk["passed"]:
            s.passed.append(tk)
            prog["passed"] += 1
            save(s, tk)
        elif head_ok and s.saved < KEEP_HEAD_OK:  # 句首念對、但其他守門沒過：留下當補位候選
            tk["filler"] = True
            s.fails.append(tk)
            s.fails.sort(key=lambda x: x["penalty"])
            save(s, tk)

    def make_pack():
        if not state["new_files"]:
            return
        pname = f"pack_{state['pack_n']:05d}.tar"
        with tarfile.open(f"{out}/packs/{pname}.part", "w") as tar:
            for f in state["new_files"]:
                tar.add(f"{out}/{f}", arcname=f)
        os.replace(f"{out}/packs/{pname}.part", f"{out}/packs/{pname}")
        prog["packs"].append(pname)
        state["pack_n"] += 1
        state["new_files"] = []

    def active(s):
        return s.scheme["id"] not in pruned and not s.done()

    rnd, stop_reason = 0, "complete"
    while True:
        if not any(active(s) for s in slots):
            break
        if (clock() - t0) / 60 > max_min:
            stop_reason = "time"
            break
        if os.path.exists(stop_file):
            stop_reason = "stop_file"
            break
        jobs = []
        for s in slots:
            if active(s):
                jobs += [s] * max(1, s.need)
        jobs.sort(key=lambda s: dur_cap(gates, len(norm_text(prep_text(s.scheme["src"], dot_style, s.scheme.get("acro"))))))
        for bi, b in enumerate(chunks(jobs, batch_n)):
            if (clock() - t0) / 60 > max_min or os.path.exists(stop_file):
                stop_reason = "time" if (clock() - t0) / 60 > max_min else "stop_file"
                break
            seed = BASE_SEED + SALT * 10 + rnd * 1000 + bi
            items = []
            for s in b:
                v = voices[s.line["voice"]]
                text_tts = prep_text(s.scheme["src"], dot_style, s.scheme.get("acro"))
                items.append({"text_tts": text_tts, "instruct": build_instruct(v["design"], accent, s.scheme["emotion"]), "cap": dur_cap(gates, len(norm_text(text_tts))) + (2.0 if s.scheme["trim"] else 0.0)})
            tg = clock()
            outs = tts.batch(items, cfg["language"], seed)
            prog["gen_s"] += clock() - tg
            for s, (wav, sr) in zip(b, outs):
                try:
                    tk = evaluate(s, wav, sr, seed, s.scheme["emotion"])
                except Exception as e:  # noqa: BLE001
                    log(f"  {s.id} 評測例外，跳過這個 take：{type(e).__name__}: {str(e)[:120]}")
                    s.tries += 1
                    stats[s.scheme["id"]]["errors"] += 1
                    prog["eval_errors"] = prog.get("eval_errors", 0) + 1
                    continue
                add_take(s, tk)
                prog["takes"] += 1
                m = tk["metrics"] or {}
                log(f"  {s.id} #{tk['take']} head={tk['head']} cut={(tk['trim'] or {}).get('cut_s')} dur={tk['trim_s']}/{s.line['dur_max']} cer={m.get('cer')} f0={m.get('f0_median_hz')} sim={m.get('anchor_sim')} {'PASS' if tk['passed'] else 'FAIL ' + ','.join(tk['fails'])} asr='{m.get('asr_text')}' head_asr='{tk['head_asr']}'")
            prog["updated"] = clock()
            write_json(f"{out}/progress.json", prog)
        if stop_reason != "complete":
            break
        rnd += 1
        prog["round"] = rnd
        for sid in sch_ids:  # 放棄「試滿 prune_after_rounds 輪仍沒有任何句首 ASR 通過」的方案
            if sid not in pruned and rnd >= plan.get("prune_after_rounds", 2) and stats[sid]["takes"] >= 3 * len(plan["lines"]) * plan.get("prune_after_rounds", 2) and stats[sid]["head_ok"] == 0:
                pruned.add(sid)
                log(f"  方案 {sid} 試了 {stats[sid]['takes']} 個 take 句首 ASR 全沒過 → 放棄")
        make_pack()
        done = sum(1 for s in slots if not active(s))
        heads = ", ".join("%s %d/%d" % (k, v["head_ok"], v["takes"]) for k, v in stats.items())
        log(f"== 第 {rnd} 輪結束：候選 {prog['passed']}/{prog['want']}、方案×句 {done}/{len(slots)} 完成、{prog['takes']} 個 take、{(clock() - t0) / 60:.1f} 分鐘；各方案句首 ASR 通過 {heads} ==")
    # ---- 收尾：每個 slot 湊不滿 want 的，用「句首念對但其他守門沒過」的 take 補位
    short = []
    for s in slots:
        have = len(s.passed)
        if have < s.want:
            filler = [f for f in s.fails if f.get("filler")][: s.want - have]
            s.passed += filler
            short.append({"slot": s.id, "passed": have, "want": s.want, "tries": s.tries, "filled": len(filler), "pruned": s.scheme["id"] in pruned, "fail_reasons": dict(Counter(f for t in s.fails for f in t["fails"]))})
    make_pack()
    state["takes_log"].close()
    by_scheme = {}
    for sid, st in stats.items():
        by_scheme[sid] = {**st, "head_ok_rate": round(st["head_ok"] / max(1, st["takes"]), 3), "pass_rate": round(st["passed"] / max(1, st["takes"]), 3), "pruned": sid in pruned}
    by_line = {}
    for s in slots:
        by_line.setdefault(s.line["id"], {})[s.scheme["id"]] = {"passed": sum(1 for t in s.passed if t["passed"]), "filler": sum(1 for t in s.passed if not t["passed"]), "tries": s.tries}
    report = {"stop_reason": stop_reason, "by_scheme": by_scheme, "by_line": by_line, "short": short, "asr_log": asr_log, "takes": prog["takes"], "elapsed_s": round(clock() - t0, 1), "gen_s_per_take": round(prog["gen_s"] / max(1, prog["takes"]), 2),
              "eval_s_per_take": round(prog["eval_s"] / max(1, prog["takes"]), 2), "salt": SALT, "batch": batch_n, "max_min": max_min, "token": token}
    write_json(f"{out}/report.json", report)
    prog.update(finished=True, phase="done", updated=clock(), stop_reason=stop_reason)
    write_json(f"{out}/progress.json", prog)
    log("DONE: %s；%d 個 take、%.1f 分鐘；%s" % (stop_reason, report["takes"], report["elapsed_s"] / 60, "；".join("%s 句首通過 %d/%d" % (k, v["head_ok"], v["takes"]) for k, v in by_scheme.items())))
    return report


def select_schemes(plan, wanted):
    """R7_SCHEMES：只保留指定的方案（未知的方案 id 直接中止）。wanted 為空 = 全部。"""
    ids = [x for x in (wanted or "").replace(" ", "").split(",") if x]
    if not ids:
        return plan
    known = {s["id"] for s in plan["lines"][0]["schemes"]}
    if set(ids) - known:
        raise ValueError(f"R7_SCHEMES 有未知的方案 {sorted(set(ids) - known)}（有 {sorted(known)}）")
    plan = json.loads(json.dumps(plan))
    for l in plan["lines"]:
        l["schemes"] = [s for s in l["schemes"] if s["id"] in ids]
    return plan


def main():
    plan = select_schemes(load_json("r7_plan.json"), os.environ.get("R7_SCHEMES"))
    cfg = load_json("voices_r3.json")
    os.makedirs(OUT, exist_ok=True)
    write_json(f"{OUT}/progress.json", {"phase": "loading", "updated": time.time(), "finished": False, "error": None, "packs": []})
    import torch

    t_boot = time.time()
    log("載入 Qwen3-TTS VoiceDesign …")
    tts = TTS()
    ev = Evaluator()
    ev.load_anchors(cfg["voices"], "/content/anchors")
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    batch_n = int(os.environ.get("R7_BATCH") or pick_batch(free_gb, 12))
    log(f"GPU {torch.cuda.get_device_name(0)}｜精度 {tts.precision}｜載入 {time.time() - t_boot:.0f}s｜剩餘 VRAM {free_gb:.1f}GB → 一批 {batch_n} 句")
    rep = run(plan, cfg, tts, ev, OUT, batch_n)
    rep.update(gpu=torch.cuda.get_device_name(0), precision=tts.precision, fp32_fallback=tts.fallback_fp32, load_s=round(time.time() - t_boot, 1))
    write_json(f"{OUT}/report.json", rep)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err = traceback.format_exc()
        traceback.print_exc()
        try:
            p = json.load(open(f"{OUT}/progress.json"))
            p.update(error=err[-1500:], updated=time.time())
            write_json(f"{OUT}/progress.json", p)
        except Exception:  # noqa: BLE001
            pass
        print("Traceback: produce_r7 failed", flush=True)
        sys.exit(1)

"""第六輪補抽（Colab VM 端）：依 r6_plan.json 為 22 句各生成多個「通過全部守門」的候選版，交給人耳挑選。

輸入（/content）：r6_plan.json、voices_r3.json、asr_equiv.json、r3_common.py、anchors/<voice_id>.mp3；選用 STOP（檔案存在就在目前這批結束後收尾）
輸出（/content/r6_out）：
  cand_wav/<sceneId>/<key>__<方案>__t<NN>.wav ＋ .json   候選（通過守門的；不足的方案另補最接近的失敗版，json 的 passed=false）
  packs/pack_NNNNN.tar                                    每一輪新增的檔案（driver 增量下載，VM 被回收最多損失一輪）
  progress.json / report.json（含縮寫樣式 A/B 的 ASR 比較）/ takes.jsonl（每個 take 的指標）

流程（輪次制，每一輪每個「方案」最多補到湊齊目標數；所有句子一起排進批次，時間不夠時每句都有進度）：
  1. 縮寫樣式 A/B：SEO／AEO 句（plan.style_test_ids）前 2 輪每句每種樣式（「S E O」空白、「S、E、O」頓號）各生 1 個 take，
     以「轉寫裡聽得到 SEO／AEO」的比例選樣式（同分比通過率，再同分選空白）。其餘縮寫句與 www 等選定後才開始；落選樣式的 take 不當候選。
  2. 每個方案：通過全部守門（語種、雜訊、拼音 CER、英文邊界、口頭禪、F0 區間、說話人、時長）＋時長守門（去頭尾靜音後 ≤ dur_max）。
  3. 音高類（pitch／www）連續 f0_high 失敗 ≥ 3 次後改用第二階情緒指令（再加「整句音高放在偏低的位置」）。
  4. 結束條件：所有方案湊齊、或每個方案用完 max_takes、或超過 R6_MAX_MIN 分鐘（CU 預算）、或 STOP 檔出現。

補抽（top-up）：plan 可帶 "fixed_style"（直接用該縮寫樣式，不做 A/B）與 "take_offset"（take 編號加上這個數，避免和第一次執行的檔名衝突）；見 r6_plan.py 的 TOPUP。

環境變數：R6_MAX_MIN（生成階段上限分鐘，預設 16）、R6_BATCH（一批幾句，預設依 VRAM）、R6_SALT（seed 加鹽）、R6_OUT
"""

import json
import os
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
from r3_common import TTS, Evaluator, build_instruct, chunks, dur_cap, gate, load_json, log, norm_text, penalty, pick_batch, prep_text  # noqa: E402

OUT = os.environ.get("R6_OUT", "/content/r6_out")
MAX_MIN = float(os.environ.get("R6_MAX_MIN", "16"))
SALT = int(os.environ.get("R6_SALT", str(int(time.time()) % 100000)))
BASE_SEED = 20261206
STYLE_ROUNDS = 2  # 縮寫樣式 A/B 的輪數（每輪每句每種樣式 1 個 take）
KEEP_FAIL = 2  # 方案湊不滿時，補幾個最接近通過的失敗版（標 passed=false）
TRIM_DB = -45  # 與 postprocess_r4.TRIM 同一個門檻
HARD_FAILS = {"yue", "sv_lang", "f0_none", "sv_event"}  # 這些失敗版不當補位候選（粵語、非中文、偵測不到音高、雜訊）
STOP_FILE = os.environ.get("R6_STOP", "/content/STOP")


def trim_duration(wav, sr):
    """去掉頭尾靜音（−45 dBFS）後的時長。候選的時長守門以這個為準（與成品 mp3 的去靜音一致）。"""
    w = np.abs(np.asarray(wav, dtype=np.float32))
    idx = np.nonzero(w > 10 ** (TRIM_DB / 20))[0]
    return float((idx[-1] - idx[0] + 1) / sr) if len(idx) else 0.0


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def acro_tokens(voice_text):
    return [t for t in ("SEO", "AEO") if t in voice_text]


class Slot:
    """一個（句子，送字方案）= 要湊齊 n_want 個候選。"""

    def __init__(self, line, scheme):
        self.line, self.scheme = line, scheme
        self.id = f"{line['id']}#{scheme['id']}"
        self.want, self.max = scheme["n_want"], line["max_takes"]
        self.passed, self.fails, self.tries = [], [], 0
        self.by_style = {}  # 縮寫樣式 A/B 期間：style → 通過的 take
        self.f0_high = 0
        self.tier = 1
        self.style = None

    def done(self):
        return len(self.passed) >= self.want or self.tries >= self.max

    @property
    def need(self):
        return max(0, min(self.want - len(self.passed), self.max - self.tries))


def choose_style(stats):
    """stats: {style: {"heard": 聽到的縮寫數, "total": 縮寫總數, "passed": 通過 take 數, "takes": take 數}} → (選定樣式, 理由)。
    先比「轉寫聽得到 SEO／AEO」的比例，同分比通過率，再同分選空白（與不展開時的差異最小）。"""
    def key(s):
        st = stats[s]
        return (st["heard"] / max(1, st["total"]), st["passed"] / max(1, st["takes"]), 1 if s == "space" else 0)

    best = max(stats, key=key)
    return best, {s: {**stats[s], "heard_rate": round(stats[s]["heard"] / max(1, stats[s]["total"]), 3), "pass_rate": round(stats[s]["passed"] / max(1, stats[s]["takes"]), 3)} for s in stats}


def plan_round(slots, style, rnd):
    """這一輪要生的 (slot, style) 清單。style 為 None 表示縮寫樣式還沒選：樣式 A/B 的句子兩種各 1 個，縮寫／www 句等待，其餘照常。"""
    jobs = []
    for s in slots:
        if s.done():
            continue
        kind = s.line["kind"]
        if style is None and kind in ("acronym", "www"):
            if s.line["style_test"] and rnd < STYLE_ROUNDS:
                jobs += [(s, "space"), (s, "comma")]
            continue
        n = s.need
        jobs += [(s, style if kind in ("acronym", "www") else None)] * n
    return jobs


def run(plan, cfg, tts, ev, out, batch_n, max_min=MAX_MIN, stop_file=STOP_FILE, clock=time.time):
    """主迴圈（tts／ev 可換成假物件做本機測試）。回傳 report。"""
    gates = cfg["gates"]
    voices = {v["id"]: v for v in cfg["voices"]}
    accent = cfg["accent"]
    must_phrases = cfg["must_have_phrases"]
    dot_style = plan.get("dot_style", cfg.get("dot_style", "dot"))
    os.makedirs(f"{out}/cand_wav", exist_ok=True)
    os.makedirs(f"{out}/packs", exist_ok=True)
    slots = [Slot(l, s) for l in plan["lines"] for s in l["schemes"]]
    for s in slots:
        s.must = [p for p in must_phrases if p in s.line["voice_text"]]
    t0 = clock()
    prog = {"phase": "generating", "round": 0, "takes": 0, "passed": 0, "want": sum(s.want for s in slots), "style": plan.get("fixed_style"), "packs": [], "started": t0, "updated": t0, "finished": False, "error": None, "gen_s": 0.0, "eval_s": 0.0}
    state = {"style": plan.get("fixed_style"), "style_info": None, "new_files": [], "pack_n": 0, "takes_log": open(f"{out}/takes.jsonl", "a", encoding="utf-8")}
    style_stats = {"space": {"heard": 0, "total": 0, "passed": 0, "takes": 0}, "comma": {"heard": 0, "total": 0, "passed": 0, "takes": 0}}
    style_takes = []  # 樣式 A/B 的明細，寫進報告

    def save_wav(s, tk):
        sc, key = s.line["id"].split("/")
        d = f"{out}/cand_wav/{sc}"
        os.makedirs(d, exist_ok=True)
        base = f"{key}__{s.scheme['id']}__t{tk['take']:02d}"
        sf.write(f"{d}/{base}.wav", tk["wav"], tk["sr"])
        meta = {k: v for k, v in tk.items() if k not in ("wav", "_emb")}
        meta.update({"id": s.line["id"], "scheme": s.scheme["id"], "kind": s.line["kind"], "voice": s.line["voice"], "text": s.line["text"], "voice_text": s.line["voice_text"], "dur_max": s.line["dur_max"]})
        write_json(f"{d}/{base}.json", meta)
        state["new_files"] += [f"cand_wav/{sc}/{base}.wav", f"cand_wav/{sc}/{base}.json"]

    def evaluate(s, st, wav, sr, seed, tier_used, emotion):
        line, sch = s.line, s.scheme
        text_tts = prep_text(sch["src"], dot_style, st)
        ref_tts = prep_text(sch["ref"], dot_style, st)
        nchar = len(norm_text(ref_tts))
        t1 = clock()
        m = ev.measure(wav, sr, ref_tts, line["voice"], lead_ignore=sch["lead_ignore"])
        prog["eval_s"] += clock() - t1
        hyp_n = m.pop("_hyp_norm", None) or norm_text(m["asr_text"])
        m.pop("_emb", None)
        gv = dict(voices[line["voice"]])
        gv["f0"] = line["f0"]
        ok, fails = gate(m, gates, gv, nchar, catchphrase=False, must_have=s.must)
        trim = trim_duration(wav, sr)
        if trim > line["dur_max"]:
            ok = False
            fails.append("dur_guard")
        heard = {t: (t in hyp_n) for t in acro_tokens(line["voice_text"])}
        s.tries += 1
        tk = {"take": s.tries + plan.get("take_offset", 0), "style": st, "tier": tier_used, "seed": seed, "text_tts": text_tts, "ref_tts": ref_tts, "emotion": emotion, "metrics": m, "passed": ok, "fails": fails, "penalty": round(penalty(m, [f for f in fails if f != "dur_guard"]) + (30 if "dur_guard" in fails else 0), 2),
              "trim_s": round(trim, 3), "acro_heard": heard, "wav": wav, "sr": sr}
        state["takes_log"].write(json.dumps({k: v for k, v in tk.items() if k != "wav"} | {"slot": s.id}, ensure_ascii=False, default=str) + "\n")
        state["takes_log"].flush()
        if "f0_high" in fails:
            s.f0_high += 1
        if s.line["emotion_tier2"] and s.tier == 1 and s.tries >= 4 and s.f0_high >= 3:
            s.tier = 2
            log(f"  {s.id} 連續 f0_high ×{s.f0_high} → 改用第二階情緒指令（音高偏低）")
        return tk

    def add_take(s, tk):
        st = tk["style"]
        if s.line["style_test"] and state["style"] is None and st:
            style_stats[st]["takes"] += 1
            style_stats[st]["passed"] += tk["passed"]
            style_stats[st]["total"] += len(tk["acro_heard"])
            style_stats[st]["heard"] += sum(tk["acro_heard"].values())
            style_takes.append({"id": s.line["id"], "style": st, "passed": tk["passed"], "fails": tk["fails"], "heard": tk["acro_heard"], "asr": tk["metrics"]["asr_text"], "cer": tk["metrics"]["cer"]})
        pool = s.by_style.setdefault(st, []) if (s.line["style_test"] and state["style"] is None and st) else None
        if tk["passed"]:
            if pool is not None:
                pool.append(tk)
            elif len(s.passed) < s.want:
                s.passed.append(tk)
                save_wav(s, tk)
                prog["passed"] += 1
        else:
            s.fails.append(tk)
            s.fails.sort(key=lambda x: x["penalty"])
            del s.fails[KEEP_FAIL * 3 :]

    def decide_style():
        style, info = choose_style(style_stats)
        state["style"], state["style_info"] = style, info
        prog["style"] = style
        log(f"縮寫樣式選定：{style}；{json.dumps(info, ensure_ascii=False)}")
        for s in slots:
            pool = s.by_style.get(style, []) if s.by_style else []
            for tk in pool[: s.want - len(s.passed)]:
                s.passed.append(tk)
                save_wav(s, tk)
                prog["passed"] += 1
            s.by_style = {}
            s.fails = [f for f in s.fails if f["style"] in (None, style)]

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

    rnd = 0
    stop_reason = "complete"
    while True:
        if all(s.done() for s in slots):
            break
        if (clock() - t0) / 60 > max_min:
            stop_reason = "time"
            break
        if os.path.exists(stop_file):
            stop_reason = "stop_file"
            break
        if state["style"] is None and rnd >= STYLE_ROUNDS:
            decide_style()
        jobs = plan_round(slots, state["style"], rnd)
        if not jobs:  # 只剩等待縮寫樣式的句子（樣式 A/B 的句子都已湊齊）→ 直接決定樣式
            if state["style"] is None:
                decide_style()
                continue
            break
        jobs.sort(key=lambda j: dur_cap(gates, len(norm_text(prep_text(j[0].scheme["src"], dot_style, j[1])))))
        for bi, b in enumerate(chunks(jobs, batch_n)):
            if (clock() - t0) / 60 > max_min or os.path.exists(stop_file):
                stop_reason = "time" if (clock() - t0) / 60 > max_min else "stop_file"
                break
            seed = BASE_SEED + SALT * 10 + rnd * 1000 + bi
            items, meta = [], []
            for s, st in b:
                emo = s.line["emotion_tier2"] if (s.tier == 2 and s.line["emotion_tier2"]) else s.scheme["emotion"]
                v = voices[s.line["voice"]]
                text_tts = prep_text(s.scheme["src"], dot_style, st)
                items.append({"text_tts": text_tts, "instruct": build_instruct(v["design"], accent, emo), "cap": dur_cap(gates, len(norm_text(text_tts)))})
                meta.append((s, st, 2 if (s.tier == 2 and s.line["emotion_tier2"]) else 1, emo))
            tg = clock()
            outs = tts.batch(items, cfg["language"], seed)
            prog["gen_s"] += clock() - tg
            for (s, st, tier_used, emo), (wav, sr) in zip(meta, outs):
                try:
                    tk = evaluate(s, st, wav, sr, seed, tier_used, emo)
                except Exception as e:  # noqa: BLE001  單一 take 評測出錯不該讓整輪掛掉
                    log(f"  {s.id} 評測例外，跳過這個 take：{type(e).__name__}: {str(e)[:120]}")
                    s.tries += 1
                    prog["eval_errors"] = prog.get("eval_errors", 0) + 1
                    continue
                add_take(s, tk)
                prog["takes"] += 1
                log(f"  {s.id} #{tk['take']} {st or '-'} T{tier_used} dur={tk['trim_s']}/{s.line['dur_max']} cer={tk['metrics']['cer']} f0={tk['metrics']['f0_median_hz']} sim={tk['metrics']['anchor_sim']} {'PASS' if tk['passed'] else 'FAIL ' + ','.join(tk['fails'])} asr='{tk['metrics']['asr_text']}'")
            prog["updated"] = clock()
            write_json(f"{out}/progress.json", prog)
        if stop_reason != "complete":
            break
        rnd += 1
        prog["round"] = rnd
        make_pack()
        done = sum(1 for s in slots if s.done())
        log(f"== 第 {rnd} 輪結束：候選 {prog['passed']}/{prog['want']}、方案 {done}/{len(slots)} 完成、{prog['takes']} 個 take、{(clock() - t0) / 60:.1f} 分鐘 ==")
    if state["style"] is None:
        decide_style()
    # ---- 收尾：湊不滿的方案補最接近的失敗版（標 passed=false，試聽頁會標示「守門未過」）
    short = []
    for s in slots:
        if len(s.passed) >= s.want:
            continue
        cands = [f for f in s.fails if not (set(f["fails"]) & HARD_FAILS) and f["style"] in (None, state["style"])]
        for tk in cands[: s.want - len(s.passed)]:
            tk["filler"] = True
            s.passed.append(tk)
            save_wav(s, tk)
        short.append({"slot": s.id, "passed": sum(1 for t in s.passed if t["passed"]), "want": s.want, "tries": s.tries, "filled": sum(1 for t in s.passed if not t["passed"]), "fail_reasons": dict(Counter(f for t in s.fails for f in t["fails"]))})
    make_pack()
    state["takes_log"].close()
    by_line = {}
    for s in slots:
        b = by_line.setdefault(s.line["id"], {"kind": s.line["kind"], "slots": {}})
        b["slots"][s.scheme["id"]] = {"passed": sum(1 for t in s.passed if t["passed"]), "filled": sum(1 for t in s.passed if not t["passed"]), "want": s.want, "tries": s.tries, "tier": s.tier}
    report = {"stop_reason": stop_reason, "style": state["style"], "style_info": state["style_info"], "style_takes": style_takes, "short": short, "by_line": by_line, "takes": prog["takes"], "passed": sum(1 for s in slots for t in s.passed if t["passed"]), "filled": sum(1 for s in slots for t in s.passed if not t["passed"]),
              "want": prog["want"], "elapsed_s": round(clock() - t0, 1), "gen_s_per_take": round(prog["gen_s"] / max(1, prog["takes"]), 2), "eval_s_per_take": round(prog["eval_s"] / max(1, prog["takes"]), 2), "salt": SALT, "batch": batch_n, "max_min": max_min}
    write_json(f"{out}/report.json", report)
    prog.update(finished=True, phase="done", updated=clock(), stop_reason=stop_reason)
    write_json(f"{out}/progress.json", prog)
    log(f"DONE: {stop_reason}；通過候選 {report['passed']}/{report['want']}（補位 {report['filled']}）、{report['takes']} 個 take、{report['elapsed_s'] / 60:.1f} 分鐘")
    return report


def main():
    plan = load_json("r6_plan.json")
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
    batch_n = int(os.environ.get("R6_BATCH") or pick_batch(free_gb, 12))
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
        print("Traceback: produce_r6 failed", flush=True)
        sys.exit(1)

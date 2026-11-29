"""複製模式量產（Colab VM 端）：798 句（扣掉已完成者）每句至少 3 個候選（T=0.9 ×2、T=0.7 ×1），套全部守門，依「守門通過＋CAM++ 相似度＋無吸氣」自動選最佳；可斷點續跑。

與 produce.py（設計模式）的差別：
  * 生成用 Qwen3-TTS-Base＋參考音檔（ICL）的聲音複製（clone_engine.CloneTTS）；沒有情緒指令，不讀 pins。
  * 每句固定先生成 3 個候選再選，不是「過一個就收」；3 個都沒過再補抽（溫度輪流 0.9／0.7），最多 MAX_TAKES（預設 6）個。
  * 句首／句尾吸氣：每個候選先 breath.strip（裁得乾淨才裁）再評測；裁不乾淨 → 守門失敗 `breath`。
  * Whisper 粵語偵測（量產要補回）只對「選中的候選」做（每個 take 都做會多花約 0.25 s）：偵測到粵語就換下一個通過的候選。
  * 評測用 fast_pitch（只算 yin，不算 pyin）與 CAM++（不算 ECAPA）省時間；守門內容不變。
  * 全部候選都沒過 → 取最接近的失敗 take（依 penalty）存成「正式檔」（wav＋sidecar status="needs_review"），不是 64 kbps 的 review mp3；finalize 會照正式流程轉檔並列入 needs_review 清單。

輸入（/content）：voice-lines.json、voices_r3.json、speaker_map.json、emotion_map.json、emotion.py、asr_equiv.json、r3_common.py、produce.py（build_items）、clone_engine.py、spk_embed.py、breath.py、
  refs.json、refs/<voice>.flac、voices_clone.json；選用 done.json（本機已完成的 id）、ids.json（只做這些 id）、STOP（放這個檔 → 目前這個 chunk 結束後收尾）
輸出（/content/produce_out）：wav/<sceneId>/<key>.wav＋.json（選中的候選，已裁吸氣；sidecar 含所有候選的指標、選中候選的 CAM++ 嵌入〔過一次 48 kbps mp3 編解碼，與上線格式同〕）、
  packs/pack_NNNNN.tar（每個 chunk 一個，driver 增量下載）、state.json、progress.json、report.json、anchors.npz（8 個參考音檔的 CAM++ 嵌入）
環境變數：PRODUCE_OUT、PRODUCE_CHUNK（每個 chunk 的句數，預設 36）、PRODUCE_BATCH（同聲音同溫度一批的句數，預設依 VRAM）、MAX_TAKES（每句最多幾個候選，預設 6）、PRODUCE_SALT、PRODUCE_LIMIT、PRODUCE_DRYRUN=1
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
for d in ("/content", HERE, os.path.join(HERE, "..", "produce"), os.path.join(HERE, "..", "r3")):
    if os.path.isdir(d) and d not in sys.path:
        sys.path.insert(0, d)
import produce  # noqa: E402  build_items／load_clone_cfg／write_json
from emotion import load_map  # noqa: E402
from r3_common import chunks, gate, load_json, log, penalty, pick_batch  # noqa: E402

OUT = os.environ.get("PRODUCE_OUT", "/content/produce_out")
CHUNK = int(os.environ.get("PRODUCE_CHUNK", "36"))
MAX_TAKES = int(os.environ.get("MAX_TAKES", "6"))
SALT = int(os.environ.get("PRODUCE_SALT", str(int(time.time()) % 100000)))
STOP_FILE = os.environ.get("PRODUCE_STOP", "/content/STOP")
BASE_SEED = 20270115
TEMPS = [0.9, 0.9, 0.7]  # 每句必有的 3 個候選
EXTRA_TEMPS = [0.9, 0.7, 0.9]  # 補抽：輪流
write_json = produce.write_json


def score_take(m, binfo, tiny):
    """候選的選擇分數（只在已通過守門的候選之間比）：對參考音檔的 CAM++ 相似度為主；扣：拼音 CER、句首吸氣被裁過（裁過的句首多少有殘留）、句中長時間的無聲雜訊（可能是句中換氣）。
    < 1 秒的音檔 x-vector 不可靠，相似度不計（只比扣分項，同分取先生成的）。"""
    sim = 0.0 if (tiny or m["duration_s"] < 1.0) else float(m.get("anchor_sim") or 0.0)
    lead = (binfo or {}).get("lead") or {}
    pen = float(m["cer"]) * 1.0 + (0.03 if lead.get("trimmed") else 0.0) + (0.02 if ((binfo or {}).get("mid_noise_ms") or 0) >= 250 else 0.0)
    return round(sim - pen, 4)


def jsonable(o):
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def codec16(wav, sr):
    from pilot_clone import codec_roundtrip  # noqa: PLC0415

    return codec_roundtrip(wav, sr)


class Runner:
    """一個 chunk 的生成／評測／選擇。tts／ev／breath_mod 可換成假物件（tests_produce_clone.py）。"""

    def __init__(self, cfg, tts, ev, breath_mod, batch_n, temps=TEMPS, extra=EXTRA_TEMPS, max_takes=MAX_TAKES, clock=time.time):
        self.cfg, self.gates, self.tts, self.ev, self.breath, self.batch_n = cfg, dict(cfg["gates"], anchor_min_dur_s=1.0), tts, ev, breath_mod, batch_n  # x-vector 對 < 1 秒的音檔不可靠 → 說話人守門只守 ≥ 1 秒的
        self.temps, self.extra, self.max_takes, self.clock = temps, extra, max_takes, clock
        self.takes_total = 0
        self.gen_s = self.eval_s = 0.0

    def gen_round(self, its, temp_of, seed):
        """its 每句生成一個候選，溫度由 temp_of(item) 決定。回傳 [(item, cand dict)]。"""
        t0 = self.clock()
        outs = self.tts.batch([{"voice": it["voice"], "text_tts": it["text_tts"], "instruct": None, "cap": it["cap"], "temp": temp_of(it)} for it in its], self.cfg["language"], seed)
        self.gen_s += self.clock() - t0
        res = []
        for it, (wav0, sr) in zip(its, outs):
            t1 = self.clock()
            try:
                wav, binfo = self.breath.strip(wav0, sr)
                m = self.ev.measure(wav, sr, it["text_tts"], it["voice"])
                ok, fails = gate(m, self.gates, it["gate_voice"], it["nchar"], catchphrase=it["catch"], must_have=it["must"], head_token=it["head_token"])
            except Exception as e:  # noqa: BLE001  一個 take 評測出錯不該讓整個 chunk 掛掉：記錄後當作沒生成（會補抽）
                log(f"  {it['id']} 評測例外，跳過這個 take：{type(e).__name__}: {str(e)[:120]}")
                self.eval_s += self.clock() - t1
                continue
            self.eval_s += self.clock() - t1
            m.pop("_emb", None)
            m.pop("_hyp_norm", None)
            if binfo.get("breath_left"):
                ok, fails = False, fails + ["breath"]
            tiny = it["nchar"] <= self.gates.get("tiny_chars", 1)
            self.takes_total += 1
            res.append((it, {"wav": wav, "sr": sr, "m": m, "binfo": binfo, "ok": ok, "fails": fails, "temp": temp_of(it), "seed": seed, "penalty": round(penalty(m, fails), 2), "score": score_take(m, binfo, tiny), "raw_dur": round(len(wav0) / sr, 3)}))
        return res

    def run_chunk(self, chunk, seed0):
        cands = {it["id"]: [] for it in chunk}
        seed = seed0
        for k, t in enumerate(self.temps):  # 第 1～3 個候選（一定要有）；評測例外沒生成的，後面補抽
            for it, c in self.gen_round(chunk, lambda _it, t=t: t, seed):
                cands[it["id"]].append(c)
            seed += 1
        rnd = 0
        while rnd < self.max_takes:  # 補抽輪數也有上限（評測一直例外時不會無限重試）
            pend = [it for it in chunk if (len(cands[it["id"]]) < len(self.temps) or not any(c["ok"] for c in cands[it["id"]])) and len(cands[it["id"]]) < self.max_takes]
            if not pend:
                break
            tt = self.extra[rnd % len(self.extra)]
            for it, c in self.gen_round(pend, lambda _it, tt=tt: tt, seed):
                cands[it["id"]].append(c)
            seed += 1
            rnd += 1
        return {it["id"]: self.select(it, cands[it["id"]]) for it in chunk}, cands

    def select(self, it, cs):
        """回傳 (選中的候選或 None, status, whisper 結果)。通過者依分數由高到低，對最高分者做 Whisper 粵語偵測，偵測到粵語就換下一個；都不行 → 最接近通過的失敗 take（needs_review）。"""
        ok = sorted([c for c in cs if c["ok"]], key=lambda c: -c["score"])
        yue_max = self.gates["yue_prob_max"]
        for c in ok:
            w = self.ev.whisper_lang(self.ev.to16k(c["wav"], c["sr"]))
            c["whisper"] = w
            tiny = it["nchar"] <= self.gates.get("tiny_chars", 1)
            if not tiny and (w.get("top") == "yue" or w.get("yue", 0.0) > yue_max):
                c["fails"] = c["fails"] + ["yue"]
                c["ok"] = False
                continue
            return c, "done"
        if not cs:
            return None, "none"
        best = min(cs, key=lambda c: c["penalty"])
        return best, "needs_review"


def main():
    cfg = load_json("voices_r3.json")
    smap = load_json("speaker_map.json")
    emap = load_map()
    clone_cfg = produce.load_clone_cfg()
    for d in ("wav", "packs"):
        os.makedirs(f"{OUT}/{d}", exist_ok=True)
    lines = json.load(open("/content/voice-lines.json", encoding="utf-8"))["lines"]
    only = set(json.load(open("/content/ids.json"))) if os.path.exists("/content/ids.json") else None
    done_local = set(json.load(open("/content/done.json"))) if os.path.exists("/content/done.json") else set()
    state = json.load(open(f"{OUT}/state.json", encoding="utf-8")) if os.path.exists(f"{OUT}/state.json") else {"lines": {}}
    done_ids = done_local | {i for i, v in state["lines"].items() if v["status"] in ("done", "needs_review")}
    want = [(i, None) for i in sorted(only)] if only is not None else None
    items, unmapped = produce.build_items(lines, cfg, smap, emap, want, "clone", clone_cfg)
    if os.environ.get("PRODUCE_LIMIT"):
        items = items[: int(os.environ["PRODUCE_LIMIT"])]
    total_requested = len(items)
    todo = sorted([it for it in items if it["id"] not in done_ids], key=lambda it: (it["voice"], it["cap"]))  # 同聲音排在一起：每個 chunk 的批次幾乎都是同一個聲音
    log(f"台詞 {total_requested} 句（要求範圍）；已完成 {total_requested - len(todo)}；待做 {len(todo)}；未列名 NPC {len(unmapped)}")
    if os.environ.get("PRODUCE_DRYRUN") == "1":
        print("DRYRUN voices:", dict(Counter(it["voice"] for it in todo)), "unmapped_npc:", len(unmapped))
        write_json(f"{OUT}/dryrun_items.json", [{k: it[k] for k in ("id", "voice", "text_tts", "nchar", "must", "catch", "head_token")} for it in todo])
        return
    prog = {"total": total_requested, "todo_at_start": len(todo), "done_this_run": 0, "failed_this_run": 0, "chunks_total": (len(todo) + CHUNK - 1) // CHUNK, "chunks_done": 0, "packs": sorted(f for f in os.listdir(f"{OUT}/packs") if f.endswith(".tar")),
            "takes": 0, "gen_s": 0.0, "eval_s": 0.0, "started": time.time(), "updated": time.time(), "finished": False, "error": None, "salt": SALT, "unmapped_npc": unmapped, "phase": "loading"}
    write_json(f"{OUT}/progress.json", prog)
    if not todo:
        prog.update(finished=True, phase="nothing_to_do", updated=time.time())
        write_json(f"{OUT}/progress.json", prog)
        write_json(f"{OUT}/report.json", {"failed": [], "note": "沒有待做的句子"})
        log("DONE: 沒有待做的句子")
        return

    import torch

    import breath as breath_mod  # noqa: PLC0415
    from clone_engine import CloneEvaluator, CloneTTS, load_refs  # noqa: PLC0415

    t_boot = time.time()
    refs = load_refs()
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    batch_n = int(os.environ.get("PRODUCE_BATCH") or max(pick_batch(free_gb, 16), 4))
    tts = CloneTTS(refs, max_batch=batch_n)
    ev = CloneEvaluator(use_whisper=True, extras=("campplus",), primary="campplus", defer_whisper=True, fast_pitch=True)
    ev.load_ref_anchors(refs)  # 錨點＝參考音檔本身（8 個聲音）
    av = sorted(refs)
    from pilot_clone import stack  # noqa: PLC0415

    np.savez_compressed(f"{OUT}/anchors.npz", voices=np.array(json.dumps(av)), campplus=stack([ev.anchor_embs["campplus"].get(v) for v in av]))
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    prog.update(phase="generating", load_s=round(time.time() - t_boot, 1), gpu=torch.cuda.get_device_name(0), precision=tts.precision, batch=batch_n, free_vram_gb=round(free_gb, 1))
    write_json(f"{OUT}/progress.json", prog)
    log(f"GPU {prog['gpu']}｜精度 {tts.precision}｜一批 {batch_n}｜載入 {prog['load_s']}s｜編碼器 {ev.encoders}（主 {ev.primary}）")

    run = Runner(cfg, tts, ev, breath_mod, batch_n)
    pack_n = len(prog["packs"])
    by_voice = {}
    for ci, chunk in enumerate(chunks(todo, CHUNK)):
        if os.path.exists(STOP_FILE):
            log("收到 STOP：在 chunk 邊界收尾")
            prog["stopped"] = True
            break
        sel, cands = run.run_chunk(chunk, BASE_SEED + SALT * 10 + ci * 100)
        new_files = []
        for it in chunk:
            c, status = sel[it["id"]]
            if c is None:
                log(f"  {it['id']} 沒有任何候選（評測全部例外）")
                continue
            d = f"{OUT}/wav/{it['scene']}"
            os.makedirs(d, exist_ok=True)
            sf.write(f"{d}/{it['key']}.wav", c["wav"], c["sr"], subtype="PCM_16")
            emb = ev.embed_one("campplus", codec16(c["wav"], c["sr"]))
            m = dict(c["m"], breath={k: c["binfo"].get(k) for k in ("lead", "tail", "breath_left", "mid_noise_ms", "ok")}, whisper=c.get("whisper"), anchor_sim_codec=round(float(np.dot(emb, ev.anchor_embs["campplus"][it["voice"]])), 4))
            takes = [{"cand": k, "temp": x["temp"], "passed": x["ok"], "fails": x["fails"], "cer": x["m"]["cer"], "f0": x["m"]["f0_median_hz"], "dur": x["m"]["duration_s"], "sim": x["m"].get("anchor_sim"), "score": x["score"], "asr": x["m"]["asr_text"], "selected": x is c}
                     for k, x in enumerate(cands[it["id"]])]
            side = {k: it[k] for k in ("id", "scene", "key", "variant", "speaker", "npc", "voice", "face", "text", "voice_text", "text_tts", "must", "dot_style")}
            side.update({"engine": "clone", "status": status, "fails": c["fails"] if status == "needs_review" else [], "attempts": len(cands[it["id"]]), "takes": takes, "metrics": m, "sample_rate": c["sr"], "emb_campplus": [round(float(x), 5) for x in emb], "ref": refs[it["voice"]]["file"]})
            write_json(f"{d}/{it['key']}.json", side)
            new_files += [f"wav/{it['scene']}/{it['key']}.wav", f"wav/{it['scene']}/{it['key']}.json"]
            state["lines"][it["id"]] = {"status": status, "attempts": len(cands[it["id"]]), "voice": it["voice"], "fails": dict(Counter(f for x in cands[it["id"]] for f in x["fails"]))}
            prog["done_this_run" if status == "done" else "failed_this_run"] += 1
            b = by_voice.setdefault(it["voice"], {"lines": 0, "done": 0, "needs_review": 0, "takes": 0, "reasons": Counter()})
            b["lines"] += 1
            b["done" if status == "done" else "needs_review"] += 1
            b["takes"] += len(cands[it["id"]])
            for x in cands[it["id"]]:
                b["reasons"].update(x["fails"])
        write_json(f"{OUT}/state.json", state)
        pname = f"pack_{pack_n:05d}.tar"
        with tarfile.open(f"{OUT}/packs/{pname}.part", "w") as tar:
            for f in new_files:
                tar.add(f"{OUT}/{f}", arcname=f)
        os.replace(f"{OUT}/packs/{pname}.part", f"{OUT}/packs/{pname}")
        pack_n += 1
        prog["packs"].append(pname)
        prog.update(chunks_done=ci + 1, takes=run.takes_total, gen_s=round(run.gen_s, 1), eval_s=round(run.eval_s, 1), updated=time.time())
        write_json(f"{OUT}/progress.json", prog)
        log(f"== chunk {ci + 1}/{prog['chunks_total']} 完成（{chunk[0]['voice']}）：通過 {prog['done_this_run']}、needs_review {prog['failed_this_run']}、累計 {run.takes_total} 個 take；生成 {run.gen_s / max(1, run.takes_total):.2f}s／評測 {run.eval_s / max(1, run.takes_total):.2f}s per take ==")
    elapsed = time.time() - prog["started"]
    for b in by_voice.values():
        b["reasons"] = dict(b["reasons"])
    report = {"engine": "clone", "requested": total_requested, "attempted": len(todo), "passed": prog["done_this_run"], "needs_review": prog["failed_this_run"], "by_voice": by_voice, "takes": run.takes_total, "takes_per_line": round(run.takes_total / max(1, prog["done_this_run"] + prog["failed_this_run"]), 2),
              "gen_s_per_take": round(run.gen_s / max(1, run.takes_total), 2), "eval_s_per_take": round(run.eval_s / max(1, run.takes_total), 2), "elapsed_s": round(elapsed, 1), "load_s": prog.get("load_s"), "gpu": prog.get("gpu"), "precision": tts.precision, "fp32_fallback": tts.fallback_fp32,
              "batch": batch_n, "chunk": CHUNK, "max_takes": MAX_TAKES, "temps": TEMPS, "stopped": bool(prog.get("stopped")), "unmapped_npc": unmapped, "encoders": ev.encoders, "primary_encoder": ev.primary}
    write_json(f"{OUT}/report.json", report)
    prog.update(finished=True, phase="done", updated=time.time())
    write_json(f"{OUT}/progress.json", prog)
    log(f"DONE: 通過 {prog['done_this_run']}／needs_review {prog['failed_this_run']}／{len(todo)}；{run.takes_total} 個 take（{report['takes_per_line']}/句）；{elapsed / 60:.1f} min")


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
        print("Traceback: produce_clone failed", flush=True)
        sys.exit(1)

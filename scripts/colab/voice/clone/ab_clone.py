"""參考句 A/B 試產（Colab VM 端，第 1.5 階段）：同一批問題句，每個聲音用「不同的參考版本（arm）」各生成 2 個候選（T=0.9 與 T=0.7 各一）。

輸入（/content，由 driver 打包上傳）：ab_plan.json、ab_refs.json、refs_ab/<arm>.flac、refs.json＋refs/<voice>.flac（8 個現行錨點，當相似度的身分基準）、voices_clone.json、voices_r3.json、speaker_map.json、
  emotion_map.json、emotion.py、asr_equiv.json、r3_common.py、spk_embed.py、clone_engine.py、breath.py、produce.py、pilot_clone.py（沿用 codec_roundtrip／stack）、voice-lines.json。選用：STOP
輸出（/content/clone_ab）：
  wav/<sceneId>/<key>__<arm>__c<N>.wav   N＝0（T=0.9）、1（T=0.7）；**已經過 breath.strip**（句首／句尾吸氣能裁乾淨的就裁掉；裁不乾淨的標 breath_left）
  takes.jsonl                          每個候選的完整指標（守門、CER、F0、各編碼器對「該 arm 的參考音檔」與「現行錨點」的相似度、吸氣偵測結果）
  embs_ab.npz／anchors_ab.npz          嵌入（新候選先過 48 kbps mp3 編解碼）與各 arm 的錨點嵌入
  refs_check.json                      每個 arm 參考音檔的逐字稿核對（Paraformer 拼音 CER、SenseVoice 語種、F0）
  report.json／progress.json，結束時打包成 /content/clone_ab.tar
@cur 不在這裡生成（沿用第一階段試產的 c0／c2）。
環境變數：AB_OUT、AB_MAX_MIN（生成階段上限分鐘，預設 14）、AB_STOP、AB_BATCH、AB_SALT
"""

import json
import os
import sys
import tarfile
import time
import traceback

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ("/content", HERE, os.path.join(HERE, "..", "produce"), os.path.join(HERE, "..", "r3")):
    if os.path.isdir(d) and d not in sys.path:
        sys.path.insert(0, d)
import breath  # noqa: E402
import pilot_clone as P  # noqa: E402  codec_roundtrip／stack／check_refs／write_json
import produce  # noqa: E402
from clone_engine import CloneEvaluator, CloneTTS, find_file, load_refs  # noqa: E402
from emotion import load_map  # noqa: E402
from r3_common import chunks, gate, load_json, log, penalty, pick_batch  # noqa: E402

OUT = os.environ.get("AB_OUT", "/content/clone_ab")
MAX_MIN = float(os.environ.get("AB_MAX_MIN", "14"))
STOP_FILE = os.environ.get("AB_STOP", "/content/STOP")
SALT = int(os.environ.get("AB_SALT", str(int(time.time()) % 100000)))
BASE_SEED = 20270105
write_json = produce.write_json


def main():
    os.makedirs(f"{OUT}/wav", exist_ok=True)
    cfg = load_json("voices_r3.json")
    smap = load_json("speaker_map.json")
    emap = load_map()
    clone_cfg = produce.load_clone_cfg()
    plan = load_json("ab_plan.json")
    gates = cfg["gates"]
    temps = plan["temperatures"]
    lines = json.load(open("/content/voice-lines.json", encoding="utf-8"))["lines"] if os.path.exists("/content/voice-lines.json") else json.load(open(os.path.join(HERE, "..", "..", "..", "audio", "voice-lines.json"), encoding="utf-8"))["lines"]
    ids = [l["id"] for l in plan["lines"]]
    items, _ = produce.build_items(lines, cfg, smap, emap, [(i, None) for i in ids], "clone", clone_cfg)
    assert len(items) == len(ids)
    by_id = {it["id"]: it for it in items}
    ab_refs = load_refs(find_file("ab_refs.json"), os.path.dirname(find_file("ab_refs.json")))  # {arm: {wav, sr, text}}
    cur_refs = load_refs()  # 8 個現行錨點（身分基準）
    all_refs = {**cur_refs, **ab_refs}
    new_arms = {v: [a for a in arms if not a.endswith("@cur")] for v, arms in plan["arms"].items()}
    total = sum(len(new_arms[l["voice"]]) for l in plan["lines"]) * len(temps)
    prog = {"phase": "loading", "takes": 0, "total_takes": total, "started": time.time(), "updated": time.time(), "finished": False, "error": None}
    write_json(f"{OUT}/progress.json", prog)
    log(f"A/B：{len(items)} 句；新 arm {new_arms}；{total} 個候選")

    import torch

    t_boot = time.time()
    tts = CloneTTS({a: r for a, r in ab_refs.items() if not a.endswith("@cur")})  # @cur 沿用試產候選，不需要 prompt
    ev = CloneEvaluator(use_whisper=False, primary=clone_cfg.get("primary_encoder"))
    if not ev.extra.names:
        raise RuntimeError(f"CAM++／ECAPA 都載入失敗：{ev.extra.errors}")
    ev.load_ref_anchors(all_refs)  # 每個 arm 與 8 個現行錨點的各編碼器嵌入；主編碼器的錨點給 measure() 的 anchor_sim 用
    av = sorted(all_refs)
    np.savez_compressed(f"{OUT}/anchors_ab.npz", voices=np.array(json.dumps(av)), **{n: P.stack([ev.anchor_embs[n].get(v) for v in av]) for n in ev.encoders})
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    batch_n = int(os.environ.get("AB_BATCH") or pick_batch(free_gb, 12))
    prog.update(phase="refs_check", load_s=round(time.time() - t_boot, 1), gpu=torch.cuda.get_device_name(0), precision=tts.precision, batch=batch_n, encoders=ev.encoders, primary=ev.primary)
    write_json(f"{OUT}/progress.json", prog)
    rc = P.check_refs(ev, ab_refs)
    for a, r in ab_refs.items():
        rc[a]["breath"] = breath.scan(r["wav"], r["sr"])
    write_json(f"{OUT}/refs_check.json", rc)
    for a, r in rc.items():
        log(f"  參考 {a}: CER(拼音)={r['cer_pinyin']} sv_lang={r['sv_lang']} f0={r['f0_median_hz']} {'OK' if r['transcript_ok'] else '※ 逐字稿與轉寫有出入'} asr='{r['asr_text']}'")

    prog.update(phase="generating")
    write_json(f"{OUT}/progress.json", prog)
    t_gen = time.time()
    takes_f = open(f"{OUT}/takes.jsonl", "a", encoding="utf-8")
    rows, embs_all = [], {n: [] for n in ev.encoders}
    stopped, gen_s, eval_s = False, 0.0, 0.0
    jobs = []  # (arm, temp_index, [item])
    for voice, arms in new_arms.items():
        vi = [it for it in items if it["voice"] == voice]
        for arm in arms:
            for ti in range(len(temps)):
                jobs.append((arm, ti, sorted(vi, key=lambda x: x["cap"])))
    for ji, (arm, ti, its) in enumerate(jobs):
        for bidx, b in enumerate(chunks(its, batch_n)):
            if os.path.exists(STOP_FILE) or (time.time() - t_gen) / 60 > MAX_MIN:
                stopped = True
                break
            seed = BASE_SEED + SALT * 10 + ji * 20 + bidx
            t0 = time.time()
            outs = tts.batch([{"voice": arm, "text_tts": it["text_tts"], "instruct": None, "cap": it["cap"], "temp": temps[ti]} for it in b], cfg["language"], seed)
            gen_s += time.time() - t0
            for it, (wav0, sr) in zip(b, outs):
                t1 = time.time()
                try:
                    wav, binfo = breath.strip(wav0, sr)
                    m = ev.measure(wav, sr, it["text_tts"], arm)
                    ok, fails = gate(m, gates, it["gate_voice"], it["nchar"], catchphrase=it["catch"], must_have=it["must"], head_token=it["head_token"])
                    if binfo.get("breath_left"):
                        ok, fails = False, fails + ["breath"]
                    embs = ev.embed_all(P.codec_roundtrip(wav, sr))
                except Exception as e:  # noqa: BLE001
                    log(f"  {it['id']} {arm} c{ti} 評測例外，跳過：{type(e).__name__}: {str(e)[:150]}")
                    prog["eval_errors"] = prog.get("eval_errors", 0) + 1
                    continue
                eval_s += time.time() - t1
                m.pop("_emb", None)
                m.pop("_hyp_norm", None)
                tag = arm.split("@")[1]
                d = f"{OUT}/wav/{it['scene']}"
                os.makedirs(d, exist_ok=True)
                sf.write(f"{d}/{it['key']}__{tag}__c{ti}.wav", wav, sr, subtype="PCM_16")
                cur = f"{it['voice']}@cur"
                rec = {"id": it["id"], "arm": arm, "voice": it["voice"], "cand": ti, "temp": temps[ti], "seed": seed, "text_tts": it["text_tts"], "passed": ok, "fails": fails, "penalty": round(penalty(m, fails), 2),
                       "sims_ref": ev.sims_all(arm, embs), "sims_cur": ev.sims_all(cur, embs), "breath": {k: binfo.get(k) for k in ("lead", "tail", "breath_left", "mid_noise_ms", "ok")}, "sample_rate": sr, "duration_raw_s": round(len(wav0) / sr, 3), **m}
                takes_f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                takes_f.flush()
                rows.append({"id": it["id"], "arm": arm, "cand": ti, "voice": it["voice"]})
                for n in ev.encoders:
                    embs_all[n].append(embs.get(n))
                prog["takes"] += 1
                log(f"  {it['id']} {arm} c{ti} dur={m['duration_s']} cer={m['cer']} f0={m['f0_median_hz']} sim_cur={rec['sims_cur'].get(ev.primary)} breath={'裁' if (binfo['lead']['trimmed'] if binfo.get('ok') else 0) else ('殘留' if binfo.get('breath_left') else '無')} {'PASS' if ok else 'FAIL ' + ','.join(fails)} asr='{m['asr_text']}'")
            prog.update(updated=time.time(), gen_s=round(gen_s, 1), eval_s=round(eval_s, 1))
            write_json(f"{OUT}/progress.json", prog)
        if stopped:
            break
    takes_f.close()
    np.savez_compressed(f"{OUT}/embs_ab.npz", rows=np.array(json.dumps(rows)), **{n: P.stack(v) for n, v in embs_all.items()})
    elapsed = time.time() - prog["started"]
    report = {"engine": "clone-ab", "arms": plan["arms"], "temperatures": temps, "takes": prog["takes"], "takes_expected": total, "stopped_early": stopped, "eval_errors": prog.get("eval_errors", 0), "gen_s_per_take": round(gen_s / max(1, prog["takes"]), 2),
              "eval_s_per_take": round(eval_s / max(1, prog["takes"]), 2), "elapsed_s": round(elapsed, 1), "load_s": prog.get("load_s"), "gpu": prog["gpu"], "precision": tts.precision, "fp32_fallback": tts.fallback_fp32, "batch": batch_n, "encoders": ev.encoders,
              "primary_encoder": ev.primary, "encoder_errors": ev.extra.errors, "whisper": False}
    write_json(f"{OUT}/report.json", report)
    prog.update(phase="done", finished=True, updated=time.time())
    write_json(f"{OUT}/progress.json", prog)
    log(f"DONE: {prog['takes']}/{total} take；{elapsed / 60:.1f} min")


def pack():
    path = f"{OUT}.tar"
    with tarfile.open(path + ".part", "w") as t:
        t.add(OUT, arcname=os.path.basename(OUT))
    os.replace(path + ".part", path)
    log(f"打包完成：{path}（{os.path.getsize(path) / 1e6:.1f} MB）")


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
        print("Traceback: ab failed", flush=True)
        try:
            pack()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
    pack()

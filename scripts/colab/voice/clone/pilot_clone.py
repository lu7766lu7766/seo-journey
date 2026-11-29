"""複製模式試產（Colab VM 端，第一階段）：pilot_plan.json 的選句 × 3 個候選，量「新管線」的一致性，並一併量舊成品（public/audio/voice）的說話人嵌入。

輸入（/content，由 driver 打包上傳）：pilot_plan.json、voice-lines.json、refs.json、refs/<voice>.flac、voices_clone.json、voices_r3.json、speaker_map.json、emotion_map.json、emotion.py、asr_equiv.json、
  r3_common.py、spk_embed.py、clone_engine.py、produce.py（沿用 build_items：文字前處理與守門只有這一份）、old_mp3/<sceneId>/<key>.mp3（目前上線的成品，798 句）。選用：STOP（放這個檔 → 目前這批結束後收尾）
輸出（/content/clone_pilot）：
  wav/<sceneId>/<key>__c<N>.wav      每個候選（24 kHz、16-bit；通過與否都留）
  takes.jsonl                       每個候選的完整機器指標（CER、F0、時長、語種、各編碼器與參考音檔錨點的相似度、守門結果）；一行一個
  anchors.npz／embs_new.npz／embs_old.npz  各編碼器的說話人嵌入（新候選：先過一次 48 kbps mp3 編解碼，和舊成品同格式；舊成品：798 句）＋ ids／聲音／F0
  refs_check.json                   8 個參考音檔的逐字稿核對（Paraformer 拼音 CER、SenseVoice 語種、F0）
  report.json／progress.json／setup 資訊；結束時打包成 /content/clone_pilot.tar
流程：載入（Base＋評測器＋額外說話人編碼器）→ 參考音檔核對 → 每個聲音、每一輪（輪 0、1＝溫度 0.9，輪 2＝溫度 0.7）一批生成 → 逐個候選評測 → 舊成品嵌入 → 打包。
說話人嵌入不是守門：試產只記錄，不擋（anchor_sim_min = null）；F0 守門用 voices_clone.json 目前的區間（沿用舊設計模式的），失敗的候選一樣保留，供重新校準。
環境變數：PILOT_OUT、PILOT_MAX_MIN（生成階段上限分鐘，預設 20）、PILOT_WHISPER（1＝載入 Whisper 做粵語偵測；預設 0，省 CU：SenseVoice 也會判粵語）、PILOT_BATCH、PILOT_SALT、PILOT_STOP、PILOT_OLD_DIR
"""

import json
import os
import subprocess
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
from clone_engine import CloneEvaluator, CloneTTS, load_refs  # noqa: E402
from emotion import load_map  # noqa: E402
from r3_common import chunks, gate, load_audio_16k, load_json, log, penalty, pick_batch  # noqa: E402

OUT = os.environ.get("PILOT_OUT", "/content/clone_pilot")
OLD_DIR = os.environ.get("PILOT_OLD_DIR", "/content/old_mp3")
MAX_MIN = float(os.environ.get("PILOT_MAX_MIN", "20"))
STOP_FILE = os.environ.get("PILOT_STOP", "/content/STOP")
SALT = int(os.environ.get("PILOT_SALT", str(int(time.time()) % 100000)))
BASE_SEED = 20261230
write_json = produce.write_json


def codec_roundtrip(wav, sr):
    """wav → 24 kHz 單聲道 mp3 48 kbps（上線格式）→ 16 kHz float32。說話人嵌入拿這個算，才跟舊成品（mp3）公平。"""
    pcm = np.asarray(wav, dtype=np.float32).tobytes()
    enc = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k", "-f", "mp3", "-"], input=pcm, capture_output=True, check=True).stdout
    dec = subprocess.run(["ffmpeg", "-v", "error", "-f", "mp3", "-i", "-", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], input=enc, capture_output=True, check=True).stdout
    return np.frombuffer(dec, dtype=np.float32).copy()


def yin_f0(w16):
    """與 Evaluator.pitch_and_shape 同一個定義的 yin F0 中位數（有能量的幀），不算 pyin（舊成品 798 句用不起）。"""
    import librosa

    hop = 256
    rms = librosa.feature.rms(y=w16, frame_length=1024, hop_length=hop)[0]
    yin = librosa.yin(w16, fmin=65, fmax=450, sr=16000, frame_length=2048, hop_length=hop)
    n = min(len(rms), len(yin))
    act = rms[:n] > 0.15 * np.max(rms)
    return float(np.median(yin[:n][act])) if act.sum() >= 3 else 0.0


def stack(vecs, dim=None):
    """向量清單（可含 None）→ float32 矩陣；缺的列補 NaN。"""
    dim = dim or next((len(v) for v in vecs if v is not None), 1)
    return np.stack([np.full(dim, np.nan, dtype=np.float32) if v is None else np.asarray(v, dtype=np.float32) for v in vecs]) if vecs else np.zeros((0, dim), dtype=np.float32)


def check_refs(ev, refs):
    """參考音檔的逐字稿核對：Paraformer 轉寫與 ref_text 比拼音 CER（0＝逐字吻合），SenseVoice 語種，F0。"""
    out = {}
    for v, r in refs.items():
        m = ev.measure(r["wav"], r["sr"], r["text"], v)
        out[v] = {"ref_text": r["text"], "asr_text": m["asr_text"], "cer_pinyin": m["cer"], "cer_char": m["cer_char"], "sv_lang": m["sv_lang"], "sv_text": m["sv_text"], "sv_event": m["sv_event"], "f0_median_hz": m["f0_median_hz"], "duration_s": m["duration_s"],
                  "transcript_ok": m["cer"] == 0.0 and m["sv_lang"] == "zh"}
    return out


def main():
    os.makedirs(f"{OUT}/wav", exist_ok=True)
    cfg = load_json("voices_r3.json")
    smap = load_json("speaker_map.json")
    emap = load_map()
    clone_cfg = produce.load_clone_cfg()
    plan = load_json("pilot_plan.json")
    gates = cfg["gates"]
    lines = json.load(open("/content/voice-lines.json", encoding="utf-8"))["lines"] if os.path.exists("/content/voice-lines.json") else json.load(open(os.path.join(HERE, "..", "..", "..", "audio", "voice-lines.json"), encoding="utf-8"))["lines"]
    ids = [l["id"] for l in plan["lines"]]
    items, unmapped = produce.build_items(lines, cfg, smap, emap, [(i, None) for i in ids], "clone", clone_cfg)
    assert len(items) == len(ids), f"pilot_plan 的句子在劇本裡找不到：{set(ids) - {i['id'] for i in items}}"
    by_id = {l["id"]: l for l in plan["lines"]}
    for it in items:
        assert it["voice"] == by_id[it["id"]]["voice"], f"{it['id']} 聲音對應與 pilot_plan 不一致：{it['voice']} vs {by_id[it['id']]['voice']}"
    K, temps = plan["candidates"], plan["temperatures"]
    total_takes = len(items) * K
    prog = {"phase": "loading", "takes": 0, "total_takes": total_takes, "round": 0, "started": time.time(), "updated": time.time(), "finished": False, "error": None}
    write_json(f"{OUT}/progress.json", prog)
    log(f"試產：{len(items)} 句 × {K} 候選 = {total_takes} take；聲音 {dict(Counter(i['voice'] for i in items))}")

    import torch

    t_boot = time.time()
    refs = load_refs()
    tts = CloneTTS(refs)
    ev = CloneEvaluator(use_whisper=os.environ.get("PILOT_WHISPER", "0") == "1", primary=clone_cfg.get("primary_encoder"))
    if not ev.extra.names and os.environ.get("PILOT_ALLOW_NO_EXTRA") != "1":
        raise RuntimeError(f"CAM++／ECAPA 都載入失敗，沒有比 WavLM 更強的說話人編碼器可用：{ev.extra.errors}")
    ev.load_ref_anchors(refs)
    av = sorted(refs)
    np.savez_compressed(f"{OUT}/anchors.npz", voices=np.array(json.dumps(av)), **{n: stack([ev.anchor_embs[n].get(v) for v in av]) for n in ev.encoders})
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    batch_n = int(os.environ.get("PILOT_BATCH") or pick_batch(free_gb, 12))
    prog.update(phase="refs_check", load_s=round(time.time() - t_boot, 1), gpu=torch.cuda.get_device_name(0), precision=tts.precision, batch=batch_n, free_vram_gb=round(free_gb, 1), encoders=ev.encoders, primary=ev.primary, encoder_errors=ev.extra.errors)
    write_json(f"{OUT}/progress.json", prog)
    log(f"GPU {prog['gpu']}｜精度 {tts.precision}｜剩餘 VRAM {free_gb:.1f}GB → 一批 {batch_n}；編碼器 {ev.encoders}（主 {ev.primary}）")

    rc = check_refs(ev, refs)
    write_json(f"{OUT}/refs_check.json", rc)
    for v, r in rc.items():
        log(f"  參考 {v}: CER(拼音)={r['cer_pinyin']} sv_lang={r['sv_lang']} f0={r['f0_median_hz']} asr='{r['asr_text']}' {'OK' if r['transcript_ok'] else '※ 逐字稿與轉寫有出入'}")

    # ------------------------------------------------------------ 生成＋評測
    prog.update(phase="generating")
    write_json(f"{OUT}/progress.json", prog)
    t_gen = time.time()
    by_voice = {}
    for it in items:
        by_voice.setdefault(it["voice"], []).append(it)
    takes_f = open(f"{OUT}/takes.jsonl", "a", encoding="utf-8")
    new_rows, new_embs = [], {n: [] for n in ev.encoders}
    stopped = False
    gen_s = eval_s = 0.0
    voice_order = list(by_voice)
    for r in range(K):
        for voice, its in by_voice.items():
            its = sorted(its, key=lambda x: x["cap"])
            for bidx, b in enumerate(chunks(its, batch_n)):
                if os.path.exists(STOP_FILE) or (time.time() - t_gen) / 60 > MAX_MIN:
                    stopped = True
                    break
                seed = BASE_SEED + SALT * 10 + r * 1000 + voice_order.index(voice) * 50 + bidx
                t0 = time.time()
                outs = tts.batch([{"voice": it["voice"], "text_tts": it["text_tts"], "instruct": None, "cap": it["cap"], "temp": temps[r]} for it in b], cfg["language"], seed)
                gen_s += time.time() - t0
                for it, (wav, sr) in zip(b, outs):
                    t1 = time.time()
                    try:
                        m = ev.measure(wav, sr, it["text_tts"], it["voice"])
                        ok, fails = gate(m, gates, it["gate_voice"], it["nchar"], catchphrase=it["catch"], must_have=it["must"], head_token=it["head_token"])
                        embs = ev.embed_all(codec_roundtrip(wav, sr))
                    except Exception as e:  # noqa: BLE001  一個 take 出錯不該讓整個試產掛掉
                        log(f"  {it['id']} c{r} 評測例外，跳過：{type(e).__name__}: {str(e)[:150]}")
                        prog["eval_errors"] = prog.get("eval_errors", 0) + 1
                        continue
                    eval_s += time.time() - t1
                    m.pop("_emb", None)
                    m.pop("_hyp_norm", None)
                    sims = ev.sims_all(it["voice"], embs)
                    d = f"{OUT}/wav/{it['scene']}"
                    os.makedirs(d, exist_ok=True)
                    sf.write(f"{d}/{it['key']}__c{r}.wav", wav, sr, subtype="PCM_16")
                    rec = {"id": it["id"], "cand": r, "voice": it["voice"], "temp": temps[r], "seed": seed, "text_tts": it["text_tts"], "nchar": it["nchar"], "passed": ok, "fails": fails, "penalty": round(penalty(m, fails), 2), "sims": sims, "sample_rate": sr, **m}
                    takes_f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                    takes_f.flush()
                    new_rows.append({"id": it["id"], "cand": r, "voice": it["voice"]})
                    for n in ev.encoders:
                        new_embs[n].append(embs.get(n))
                    prog["takes"] += 1
                    log(f"  {it['id']} {it['voice']} c{r} dur={m['duration_s']} cer={m['cer']} f0={m['f0_median_hz']} sim={sims} {'PASS' if ok else 'FAIL ' + ','.join(fails)} asr='{m['asr_text']}'")
                prog.update(round=r, updated=time.time(), gen_s=round(gen_s, 1), eval_s=round(eval_s, 1))
                write_json(f"{OUT}/progress.json", prog)
            if stopped:
                break
        if stopped:
            break
    takes_f.close()
    np.savez_compressed(f"{OUT}/embs_new.npz", rows=np.array(json.dumps(new_rows)), **{n: stack(v) for n, v in new_embs.items()})

    # ------------------------------------------------------------ 舊成品（目前上線的 798 句）的說話人嵌入
    prog.update(phase="old_audio", updated=time.time())
    write_json(f"{OUT}/progress.json", prog)
    all_items, _ = produce.build_items(lines, cfg, smap, emap, None, "clone", clone_cfg)
    old_rows, old_embs = [], {n: [] for n in ev.encoders}
    for it in all_items:
        p = f"{OLD_DIR}/{it['scene']}/{it['key']}.mp3"
        if not os.path.exists(p):
            continue
        try:
            w16 = load_audio_16k(p)
            e = ev.embed_all(w16)
            f0 = yin_f0(w16)
        except Exception as ex:  # noqa: BLE001
            log(f"  舊成品 {it['id']} 失敗：{type(ex).__name__}: {str(ex)[:100]}")
            continue
        old_rows.append({"id": it["id"], "voice": it["voice"], "duration_s": round(len(w16) / 16000, 3), "f0": round(f0, 1)})
        for n in ev.encoders:
            old_embs[n].append(e.get(n))
    np.savez_compressed(f"{OUT}/embs_old.npz", rows=np.array(json.dumps(old_rows)), **{n: stack(v) for n, v in old_embs.items()})
    log(f"舊成品嵌入：{len(old_rows)} 句")

    elapsed = time.time() - prog["started"]
    report = {"engine": "clone", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "mode": "ICL（x_vector_only_mode=False）", "items": len(items), "candidates_per_line": K, "temperatures": temps, "takes": prog["takes"], "takes_expected": total_takes, "stopped_early": stopped,
              "eval_errors": prog.get("eval_errors", 0), "gen_s_per_take": round(gen_s / max(1, prog["takes"]), 2), "eval_s_per_take": round(eval_s / max(1, prog["takes"]), 2), "elapsed_s": round(elapsed, 1), "load_s": prog.get("load_s"), "gpu": prog["gpu"], "precision": tts.precision,
              "fp32_fallback": tts.fallback_fp32, "batch": batch_n, "encoders": ev.encoders, "primary_encoder": ev.primary, "encoder_errors": ev.extra.errors, "whisper": os.environ.get("PILOT_WHISPER", "0") == "1", "old_audio": len(old_rows), "unmapped_npc": unmapped}
    write_json(f"{OUT}/report.json", report)
    prog.update(phase="done", finished=True, updated=time.time())
    write_json(f"{OUT}/progress.json", prog)
    log(f"DONE: {prog['takes']}/{total_takes} take；{elapsed / 60:.1f} min；生成 {report['gen_s_per_take']}s/take、評測 {report['eval_s_per_take']}s/take")


def pack():
    """把輸出資料夾打包成單一 tar，driver 只下載這一個檔（省掉逐檔下載與逾時風險）。"""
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
        print("Traceback: pilot failed", flush=True)
        try:
            pack()  # 失敗也要把已生成的東西帶回來
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
    pack()

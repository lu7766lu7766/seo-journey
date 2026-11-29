"""複製模式的 Colab VM 環境準備（由 `colab exec -f setup_vm_clone.py` 執行）。

和 ../r3/setup_vm_r3.py 的差別：不下載 VoiceDesign 與 Whisper（試產不用 Whisper；量產要時設 SETUP_WHISPER=1），改下載 Qwen3-TTS-12Hz-1.7B-Base（Apache-2.0、公開、不需要 token），
並安裝 speechbrain、**預先載入並試跑 CAM++ 與 ECAPA 兩個說話人編碼器**，把結果寫進 /content/setup_report.json 的 `extra_encoders`（可用的編碼器清單）與 `encoder_errors`。
driver 看到 extra_encoders 是空的就在正式開跑前中止（不燒 CU）。不需要、也不使用任何 Hugging Face token。
"""

import json
import os
import shutil
import subprocess
import sys
import time

REPORT = {}


def run(cmd, check=True):
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check).returncode


def pip_install(packages, check=True):
    uv = shutil.which("uv")
    if uv:
        return run([uv, "pip", "install", "--system", "--quiet", *packages], check=check)
    return run([sys.executable, "-m", "pip", "install", "-q", *packages], check=check)


def timed(label, fn):
    t0 = time.time()
    r = fn()
    REPORT[label] = round(time.time() - t0, 1)
    print(f"[計時] {label}: {REPORT[label]}s", flush=True)
    return r


def main():
    import torch

    print("torch:", torch.__version__, "cuda:", torch.cuda.is_available(), flush=True)
    if not torch.cuda.is_available():
        raise RuntimeError("沒有 CUDA GPU")
    p = torch.cuda.get_device_properties(0)
    print(f"GPU {p.name} VRAM {p.total_memory / 1024**3:.1f} GiB", flush=True)
    REPORT["gpu"] = p.name

    timed("pip_install_s", lambda: pip_install(["qwen-tts", "opencc-python-reimplemented", "sox", "funasr", "librosa", "pypinyin", "soundfile"]))
    rc = timed("pip_speechbrain_s", lambda: pip_install(["speechbrain"], check=False))
    REPORT["speechbrain_pip_rc"] = rc
    if shutil.which("sox") is None:
        run(["apt-get", "install", "-y", "-qq", "sox"], check=False)
    if shutil.which("ffmpeg") is None:
        run(["apt-get", "install", "-y", "-qq", "ffmpeg"], check=False)

    from huggingface_hub import snapshot_download

    pats = [("Qwen/Qwen3-TTS-12Hz-1.7B-Base", None), ("microsoft/wavlm-base-plus-sv", ["*.json", "*.bin", "*.safetensors", "*.txt"])]
    if os.environ.get("SETUP_WHISPER") == "1":
        pats.append(("openai/whisper-large-v3", ["*.json", "model.safetensors", "*.txt"]))
    for repo, patterns in pats:
        timed(f"download_{repo.split('/')[1]}_s", lambda r=repo, pt=patterns: snapshot_download(r, allow_patterns=pt))

    sys.path.insert(0, "/content")
    import numpy as np
    from funasr import AutoModel

    def load(label, candidates):
        for kw, why in candidates:
            t0 = time.time()
            try:
                m = AutoModel(device="cuda:0", disable_update=True, **kw)
                REPORT[f"load_{label}"] = {"source": why, "s": round(time.time() - t0, 1)}
                print(f"{label} 載入 OK（{why}，{time.time() - t0:.0f}s）", flush=True)
                return m
            except Exception as e:  # noqa: BLE001
                print(f"{label} 用 {why} 失敗：{type(e).__name__}: {str(e)[:150]}", flush=True)
        raise RuntimeError(f"{label} 載入失敗")

    asr = load("paraformer", [({"model": "paraformer-zh", "hub": "hf"}, "huggingface"), ({"model": "paraformer-zh"}, "modelscope")])
    sv = load("sensevoice", [({"model": "FunAudioLLM/SenseVoiceSmall", "hub": "hf"}, "huggingface"), ({"model": "iic/SenseVoiceSmall"}, "modelscope")])
    asr.generate(input=np.zeros(16000, dtype=np.float32))
    sv.generate(input=np.zeros(16000, dtype=np.float32), language="auto", use_itn=True)

    # 說話人編碼器：載入並對 1 秒雜訊試跑，確認輸出是 192 維
    from spk_embed import LOADERS

    ok, errs = [], {}
    rng = np.random.default_rng(0)
    probe = (rng.standard_normal(16000) * 0.05).astype(np.float32)
    for name, cls in LOADERS.items():
        try:
            enc = timed(f"load_{name}_s", cls)
            e = enc.embed(probe)
            REPORT[f"{name}_dim"] = int(len(e))
            assert len(e) >= 64 and np.isfinite(e).all(), f"{name} 輸出異常：{e.shape}"
            ok.append(name)
        except Exception as e:  # noqa: BLE001
            errs[name] = f"{type(e).__name__}: {str(e)[:300]}"
            print(f"說話人編碼器 {name} 不可用：{errs[name]}", flush=True)
    REPORT["extra_encoders"] = ok
    REPORT["encoder_errors"] = errs
    with open("/content/setup_report.json", "w") as fh:
        json.dump(REPORT, fh, ensure_ascii=False, indent=1)
    print("SETUP_REPORT", json.dumps(REPORT, ensure_ascii=False), flush=True)
    print("SETUP_DONE", flush=True)


main()

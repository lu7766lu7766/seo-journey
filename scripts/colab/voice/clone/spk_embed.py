"""說話人嵌入：比 WavLM-base-plus-sv 更強、授權可商用的模型（複製模式的一致性量測與說話人守門用）。

  * campplus  CAM++（3D-Speaker／FunASR，Apache-2.0；權重 HF `funasr/campplus`，中文大量說話人訓練，192 維）。經 funasr `AutoModel("cam++")` 載入，先試 Hugging Face、失敗才退回 ModelScope。
  * ecapa     ECAPA-TDNN（SpeechBrain，權重 HF `speechbrain/spkrec-ecapa-voxceleb`，宣告 Apache-2.0；訓練資料是 VoxCeleb，192 維）。
  * wavlm     舊的 WavLM-base-plus-sv（microsoft，在 r3_common.Evaluator 裡），保留當對照，不在這裡載入。

每個編碼器獨立、可缺：載入失敗只記錄在 `errors`，不中止（至少要有一個 extra 才有意義，由呼叫端檢查）。
太短的音檔（< 1 秒，例如「嗯。」0.32 秒）一律重複鋪滿到 1 秒再算（與 r3_common.Evaluator.embed 同一個做法）。
不在這裡 import torch／funasr／speechbrain（模組層級只依賴 numpy），載入時才 import，本機測試可用假編碼器。
"""

import time

import numpy as np

SR = 16000
MIN_SAMPLES = 16000


def _log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def unit(v):
    v = np.asarray(v, dtype=np.float32).reshape(-1)
    return v / (np.linalg.norm(v) + 1e-9)


def pad_short(w16, min_samples=MIN_SAMPLES):
    w = np.asarray(w16, dtype=np.float32)
    if len(w) < min_samples:
        w = np.tile(w, int(np.ceil(min_samples / max(1, len(w)))))[:min_samples]
    return w


class CamPlus:
    """CAM++：funasr AutoModel('cam++')，generate(input=float32 波形) → [{'spk_embedding': Tensor(1, 192)}]。"""

    name = "campplus"

    def __init__(self, device="cuda:0"):
        from funasr import AutoModel

        last = None
        for kw, why in (({"model": "cam++", "hub": "hf"}, "HF funasr/campplus"), ({"model": "cam++"}, "ModelScope iic/speech_campplus_sv_zh-cn_16k-common")):
            t0 = time.time()
            try:
                self.model = AutoModel(device=device, disable_update=True, **kw)
                _log(f"CAM++ 載入完成（{why}，{time.time() - t0:.0f}s）")
                return
            except Exception as e:  # noqa: BLE001
                last = e
                _log(f"CAM++ 用 {why} 載入失敗（{type(e).__name__}: {str(e)[:100]}），換下一個")
        raise RuntimeError(f"CAM++ 所有來源都載入失敗：{last}")

    def embed(self, w16):
        res = self.model.generate(input=pad_short(w16))
        e = res[0]["spk_embedding"]
        return unit(e.detach().float().cpu().numpy())


class Ecapa:
    """SpeechBrain ECAPA-TDNN（VoxCeleb）。encode_batch(Tensor[1, T]) → Tensor[1, 1, 192]。"""

    name = "ecapa"
    SOURCE = "speechbrain/spkrec-ecapa-voxceleb"

    def __init__(self, device="cuda"):
        import torch

        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:  # speechbrain < 1.0
            from speechbrain.pretrained import EncoderClassifier
        self.torch = torch
        self.device = device
        t0 = time.time()
        self.model = EncoderClassifier.from_hparams(source=self.SOURCE, savedir="/content/pretrained_ecapa", run_opts={"device": device})
        _log(f"ECAPA-TDNN 載入完成（{time.time() - t0:.0f}s）")

    def embed(self, w16):
        torch = self.torch
        with torch.no_grad():
            x = torch.from_numpy(pad_short(w16)).float().unsqueeze(0).to(self.device)
            e = self.model.encode_batch(x)
        return unit(e.reshape(-1).detach().float().cpu().numpy())


LOADERS = {"campplus": CamPlus, "ecapa": Ecapa}


class ExtraEncoders:
    """一組可缺的額外說話人編碼器。loaders 可換成假的（測試用）：{名稱: 無參數可呼叫、回傳有 .embed(w16) 的物件}。"""

    def __init__(self, want=("campplus", "ecapa"), loaders=None):
        self.enc, self.errors = {}, {}
        loaders = loaders or LOADERS
        for n in want:
            try:
                self.enc[n] = loaders[n]()
            except Exception as e:  # noqa: BLE001
                self.errors[n] = f"{type(e).__name__}: {str(e)[:200]}"
                _log(f"說話人編碼器 {n} 不可用：{self.errors[n]}")

    @property
    def names(self):
        return list(self.enc)

    def embed(self, name, w16):
        return self.enc[name].embed(w16)

    def embed_all(self, w16):
        out = {}
        for n, e in self.enc.items():
            try:
                out[n] = e.embed(w16)
            except Exception as ex:  # noqa: BLE001  單一音檔失敗不該讓整批掛掉；記成 None，分析時略過
                _log(f"{n} 嵌入失敗（{type(ex).__name__}: {str(ex)[:80]}）")
                out[n] = None
        return out

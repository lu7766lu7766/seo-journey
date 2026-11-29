"""複製模式引擎（Voice Design → Clone）：Qwen3-TTS-12Hz-1.7B-Base（Apache-2.0、公開、不需要 token）＋ ICL 參考音檔，每個聲音建一次可重用的 clone prompt。

為什麼：第二～七輪的量產是 VoiceDesign 每句「照文字描述重新設計聲音」，同一個描述每次抽樣音高、音色都會飄（使用者實測：一個角色聽起來有很多種聲音）。
複製模式用使用者選定的那一段錄音（clone/refs/<voice>.flac）當參考，所有台詞都從同一個說話人條件出發。Base 模型不吃情緒指令，情緒只剩文字與標點。

與 r3_common 的關係：`CloneTTS` 繼承 `TTS`（精度選擇、fp16 出現 NaN／削波 → fp32 重載重生都沿用），`CloneEvaluator` 繼承 `Evaluator`（Paraformer 拼音 CER、SenseVoice 語種、yin F0、WavLM 都沿用），
只換「生成」與「說話人嵌入」。文字前處理（prep_text）與守門（gate）完全沿用 r3_common，不在這裡重複。

模組層級只依賴 numpy／soundfile／r3_common，沒有 torch／qwen_tts 的 import（測試用假模型）。
"""

import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in ("/content", HERE, os.path.join(HERE, "..", "r3")):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)
from r3_common import GEN_KW, TTS, Evaluator, cos, log, set_seed, tok_budget  # noqa: E402
from spk_embed import ExtraEncoders, unit  # noqa: E402

BASE_NAME = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
PRIMARY_ORDER = ("campplus", "ecapa", "wavlm")  # 說話人守門與 anchor_sim 用哪一個：第一個載入成功的


def find_file(name):
    for d in (HERE, "/content", os.path.join(HERE, "..", "r3")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    raise FileNotFoundError(name)


def load_refs(refs_json=None, refs_dir=None):
    """refs.json → {voice: {"wav": float32 單聲道, "sr": 取樣率, "text": ref_text, "file": 檔名, "duration_s": 秒數}}。檔案缺、取樣率或長度與記錄不符就直接丟例外。"""
    import soundfile as sf

    refs_json = refs_json or find_file("refs.json")
    meta = json.load(open(refs_json, encoding="utf-8"))["voices"]
    base = refs_dir or os.path.dirname(os.path.abspath(refs_json))
    out = {}
    for v, m in meta.items():
        path = os.path.join(base, m["file"]) if os.path.exists(os.path.join(base, m["file"])) else os.path.join(base, os.path.basename(m["file"]))
        w, sr = sf.read(path, dtype="float32")
        if w.ndim > 1:
            w = w.mean(axis=1)
        if sr != m["sample_rate"] or abs(len(w) / sr - m["duration_s"]) > 0.01:
            raise ValueError(f"{v} 參考音檔 {path} 與 refs.json 不符（{sr} Hz／{len(w) / sr:.3f}s vs {m['sample_rate']}／{m['duration_s']}）")
        if not m["ref_text"].strip():
            raise ValueError(f"{v} 的 ref_text 是空的")
        out[v] = {"wav": w.astype(np.float32), "sr": int(sr), "text": m["ref_text"], "file": m["file"], "duration_s": m["duration_s"]}
    return out


def build_prompts(model, refs):
    """每個聲音建一次可重用的 clone prompt（ICL：參考音檔＋逐字稿）。回傳 {voice: VoiceClonePromptItem}。"""
    prompts = {}
    for v, r in refs.items():
        items = model.create_voice_clone_prompt(ref_audio=(r["wav"], r["sr"]), ref_text=r["text"], x_vector_only_mode=False)
        prompts[v] = items[0]
    log(f"clone prompt 建立完成：{sorted(prompts)}")
    return prompts


def _sub_batches(items, n):
    """同聲音、同溫度的 take 才放同一批（同一批的 prompt 與取樣參數一致）。回傳 [(原始索引清單, items)]。"""
    groups = {}
    for i, it in enumerate(items):
        groups.setdefault((it["voice"], it.get("temp")), []).append(i)
    out = []
    for idxs in groups.values():
        for k in range(0, len(idxs), n):
            out.append(idxs[k : k + n])
    return out


def clone_batch(model, prompts, items, lang, seed, max_batch=12, torch_mod=None):
    """items: [{voice, text_tts, cap, temp(可無)}] → [(wav, sr)]（順序同 items）。不同聲音／溫度分開批；OOM 折半重試（同 design_batch）。"""
    torch = torch_mod
    if torch is None:
        import torch  # noqa: PLC0415

    out = [None] * len(items)
    for bi, idxs in enumerate(_sub_batches(items, max_batch)):
        sub = [items[i] for i in idxs]
        res = _one_batch(model, prompts, sub, lang, seed + bi, torch)
        for i, r in zip(idxs, res):
            out[i] = r
    return out


def _one_batch(model, prompts, sub, lang, seed, torch):
    set_seed(seed)
    kw = dict(GEN_KW)
    t = sub[0].get("temp")
    if t is not None:
        kw["temperature"] = t
        kw["subtalker_temperature"] = t
    try:
        wavs, sr = model.generate_voice_clone(text=[it["text_tts"] for it in sub], language=[lang] * len(sub), voice_clone_prompt=[prompts[it["voice"]] for it in sub], max_new_tokens=tok_budget(sub), **kw)
        return [(np.asarray(w, dtype=np.float32), sr) for w in wavs]
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        if len(sub) == 1:
            raise
        h = len(sub) // 2
        return _one_batch(model, prompts, sub[:h], lang, seed, torch) + _one_batch(model, prompts, sub[h:], lang, seed + 1, torch)


class CloneTTS(TTS):
    """Base 模型的載入與批次複製。prompt 綁定「目前這個 model 物件」：fp16 失敗改 fp32 重載後（TTS.batch 會換掉 self.model）會自動重建，不會拿舊模型的張量去用。"""

    NAME = BASE_NAME

    def __init__(self, refs, loader=None, torch_mod=None, gen=None, builder=None, max_batch=12):
        self.refs = refs
        self._builder = builder or build_prompts
        self._prompts, self._prompts_model = None, None
        self.max_batch = max_batch
        super().__init__(loader=loader, torch_mod=torch_mod, gen=gen or self._gen)

    def _gen(self, model, items, lang, seed):
        if self._prompts_model is not model:
            self._prompts, self._prompts_model = self._builder(model, self.refs), model
        return clone_batch(model, self._prompts, items, lang, seed, self.max_batch, self.torch)


def fast_pitch_and_shape(w16):
    """Evaluator.pitch_and_shape 的快速版：只算 yin（與原版同一個 F0 定義：能量 > 15% 峰值的幀的 yin 中位數）、尾端能量比、有聲能量起點；pyin 相關欄位（f0_pyin、lead_pyin）給 f0／None。"""
    import librosa

    hop = 256
    rms = librosa.feature.rms(y=w16, frame_length=1024, hop_length=hop)[0]
    yin = librosa.yin(w16, fmin=65, fmax=450, sr=16000, frame_length=2048, hop_length=hop)
    n = min(len(rms), len(yin))
    act = rms[:n] > 0.15 * np.max(rms)
    f0_med = float(np.median(yin[:n][act])) if act.sum() >= 3 else 0.0

    def first_run(flags, k=3):
        run = 0
        for i, flag in enumerate(flags):
            run = run + 1 if flag else 0
            if run >= k:
                return (i - k + 1) * hop / 16000
        return None

    t_onset = first_run(rms > 0.02 * np.max(rms))
    speech = rms[rms > 0.25 * np.max(rms)] if len(rms) else rms
    tail_ratio = float(np.mean(rms[-3:]) / (np.median(speech) + 1e-9)) if len(speech) else 0.0
    return {"f0": f0_med, "f0_pyin": f0_med, "voiced_frames": int(act.sum()), "lead_pyin": None, "tail_ratio": tail_ratio, "t_onset": t_onset}


class CloneEvaluator(Evaluator):
    """Evaluator ＋ 額外說話人編碼器（CAM++／ECAPA）。錨點＝參考音檔本身（高品質 FLAC，不是 48 kbps mp3）。
    `embed()` 回傳「主編碼器」的嵌入（measure() 的 anchor_sim 與 produce.py 的 center_sim 用它）；`embed_all()` 回傳所有編碼器的嵌入（一致性量測用）。"""

    def __init__(self, use_whisper=True, extras=("campplus", "ecapa"), primary=None, loaders=None, defer_whisper=False, fast_pitch=False):
        super().__init__(use_whisper=use_whisper)
        # defer_whisper（量產）：Whisper 載入但 measure() 不跑（每個 take 省約 0.25 s）；只對「選中的候選」另外呼叫 whisper_lang() 做粵語偵測
        self._whisper = self.wmodel if defer_whisper else None
        if defer_whisper:
            self.wmodel = None
        # fast_pitch（量產）：F0 只用 yin（守門本來就只看 yin 中位數），不算 pyin（lead_pyin 只記錄、不擋；每個 take 省約 0.4 s）
        if fast_pitch:
            self.pitch_and_shape = fast_pitch_and_shape
        self.extra = ExtraEncoders(extras, loaders)
        avail = ["wavlm"] + self.extra.names
        self.primary = primary or next(n for n in PRIMARY_ORDER if n in avail)
        if primary and primary not in avail:
            raise RuntimeError(f"指定的主說話人編碼器 {primary} 不可用（可用：{avail}；錯誤：{self.extra.errors}）")
        self.encoders = avail
        self.anchor_embs = {}
        log(f"說話人編碼器：可用 {avail}；主編碼器 {self.primary}；失敗 {self.extra.errors or '無'}")

    def whisper_lang(self, w16):
        """對單一音檔做 Whisper 語種偵測（defer_whisper 模式用）；沒載入 Whisper 就回傳空結果。"""
        if self._whisper is None:
            return {"top": None, "yue": 0.0, "zh": 0.0, "top4": {}}
        self.wmodel = self._whisper
        try:
            return self.detect_language(w16)
        finally:
            self.wmodel = None

    def embed_one(self, name, w16):
        return Evaluator.embed(self, w16) if name == "wavlm" else self.extra.embed(name, w16)

    def embed(self, w16):
        return self.embed_one(self.primary, w16)

    def embed_all(self, w16):
        out = {"wavlm": Evaluator.embed(self, w16)}
        out.update(self.extra.embed_all(w16))
        return out

    def load_ref_anchors(self, refs):
        """參考音檔（24 kHz FLAC）→ 16 kHz → 每個編碼器的錨點嵌入；self.anchors 設成主編碼器的（anchor_sim 用）。"""
        self.anchor_embs = {n: {} for n in self.encoders}
        for v, r in refs.items():
            w16 = self.to16k(r["wav"], r["sr"])
            for n, e in self.embed_all(w16).items():
                if e is not None:
                    self.anchor_embs[n][v] = unit(e)
        self.anchors = dict(self.anchor_embs[self.primary])
        log(f"參考音檔錨點載入：{sorted(self.anchors)}（編碼器 {self.encoders}）")

    def sims_all(self, voice, embs):
        """{編碼器: 與該聲音錨點的餘弦}（嵌入缺的編碼器略過）。"""
        return {n: round(cos(self.anchor_embs[n][voice], e), 4) for n, e in embs.items() if e is not None and voice in self.anchor_embs.get(n, {})}

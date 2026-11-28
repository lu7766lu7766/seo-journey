"""第六輪測試用的假 TTS／假評測器（不需 GPU）：給 tests_r6.py 與 tests_r6_e2e.py 用。"""
import numpy as np

from r3_common import norm_text


class FakeTTS:
    precision = "bf16"
    fallback_fp32 = False

    def __init__(self, dur_fn=None):
        self.calls = []
        self.dur_fn = dur_fn or (lambda it: 0.5 + 0.2 * len(it["text_tts"]))

    def batch(self, items, lang, seed):
        outs = []
        for it in items:
            self.calls.append((it, seed))
            sr = 24000
            dur = self.dur_fn(it)
            t = np.arange(int(sr * dur)) / sr
            w = (0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
            w[0] = 0.5 if "偏低的位置" in it["instruct"] else 0.25  # 假評測器靠第一個取樣判斷「有沒有改用低音指令」
            outs.append((w, sr))
        return outs


class FakeEval:
    def __init__(self, heard_by_style=None, f0_high_until_tier2=(), fail_all=(), hard_fail=(), noise=True):
        self.heard = heard_by_style or {"space": 0.2, "comma": 0.9}
        self.f0_high_lines = set(f0_high_until_tier2)
        self.fail_all = set(fail_all)
        self.hard_fail = set(hard_fail)
        self.noise = noise
        self.n = 0

    def measure(self, wav, sr, ref, voice_id, lead_ignore=False):
        self.n += 1
        h = (self.n * 0.6180339) % 1.0  # 決定性偽隨機
        comma = "、" in ref and any(a in ref for a in ("S、E、O", "A、E、O", "G、E、O"))
        spaced = any(a in ref for a in ("S E O", "A E O", "G E O"))
        style = "comma" if comma else "space" if spaced else None
        acro = [a for a in ("SEO", "AEO") if a in norm_text(ref)]
        heard = style is None or h < self.heard[style]
        hyp = norm_text(ref) if heard else norm_text(ref).replace("SEO", "ICU").replace("AEO", "AU")
        f0 = 210.0
        for lid in self.f0_high_lines:
            if lid in ref or ref in self._ref_of.get(lid, ""):
                f0 = 210.0 if wav[0] > 0.4 else 400.0  # 第二階（低音）指令才壓得下來
        m = dict(duration_s=len(wav) / sr, chars_per_s=5.0, asr_text=hyp, cer=0.0, cer_char=0.0, cer_edge=0, english_warn=[], lead_interj="", tail_la_as_le=False, equiv_applied=[], lang_top="zh", yue_prob=0.0, zh_prob=1.0, sv_lang="zh", sv_event="Speech", sv_emotion="NEUTRAL", sv_text=hyp,
                 f0_median_hz=f0, f0_pyin_hz=f0, voiced_frames=100, lead_s=0.1, tail_ratio=0.2, anchor_sim=0.9, _hyp_norm=hyp, _emb=np.zeros(4))
        if self.noise and h > 0.93 and not self.fail_all:
            m["cer"] = 0.3  # 約 7% 的 take 念錯
        if any(x in ref for x in self.fail_all):
            m["cer"] = 0.5
        if any(x in ref for x in self.hard_fail):
            m["sv_lang"] = "yue"
        return m

    _ref_of = {}

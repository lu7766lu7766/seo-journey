"""第七輪計畫（本機）：festival 三句凜的「SEO 評審白鷺凜講評：…」——SEO 在**句首**時，不論「SEO／S E O／S、E、O」，TTS 都念成「四歐／思歐／CO」（E 被吞掉）；
同樣的寫法放在句中卻念得對。這個腳本把「送字方案」寫成 r7_plan.json，VM 端的 produce_r7.py 照這份計畫生成；單元測試（tests_r7.py）也檢查它。

方案（scheme）：
  pre    (a) 前綴墊字再裁切：「本次的，S、E、O 評審…」→ 生成後裁掉「本次的，」（lead_trim.trim_prefix，切點落在逗號停頓的靜音正中央）
  um     (c) 語氣停頓字再裁切：「嗯，S、E、O 評審…」→ 同樣裁切
  dash   (b) 「S-E-O 評審…」
  dots   (b) 「S. E. O. 評審…」
  split  (c) 「S，E，O 評審…」（字母之間用逗號隔開）
情緒指令、F0 上限、時長上限沿用第六輪（r6_plan.build_plan）。守門 = 第六輪全部守門＋句首縮寫守門（ASR 開頭必須是 SEO，lead_trim.head_check）。

用法：python3 r7_plan.py            # 重新產生 r7_plan.json
      python3 r7_plan.py --check    # 只檢查現有檔案與重算結果一致
"""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "r3"))
import r6_plan  # noqa: E402
from lead_trim import PREFIX  # noqa: E402
from r3_common import load_json  # noqa: E402

PLAN = HERE / "r7_plan.json"
IDS = ["festival/87befd36491a", "festival/a100a77df946", "festival/af3037071ad0"]
N_WANT = 3  # 每句每方案要幾個通過守門（含句首縮寫守門）的候選
MAX_TAKES = 9  # 每句每方案最多生幾個 take（預算：0.5 CU）
PRUNE_AFTER = 6  # 一個方案（三句合計）已經試了 PRUNE_AFTER×3 個 take 卻沒有任何一個句首 ASR 通過 → 放棄該方案，把預算留給其他方案
UM = "嗯，"
SPLIT = "S，E，O"

# (id, 說明, 送字前綴, 縮寫寫法, 是否裁切)。縮寫寫法："comma" = prep_text 展開成「S、E、O」；其餘是直接給的字串（取代句首的 SEO）；
SCHEMES = [
    ("pre", "(a) 前綴「本次的，」再裁切", PREFIX, "comma", True),
    ("um", "(c) 語氣字「嗯，」再裁切", UM, "comma", True),
    ("dash", "(b) S-E-O", "", "S-E-O", False),
    ("dots", "(b) S. E. O.", "", "S. E. O.", False),
    ("split", "(c) S，E，O（逗號隔開）", "", SPLIT, False),
]
LABELS = {sid: label for sid, label, *_ in SCHEMES}


def build_plan():
    base = {l["id"]: l for l in r6_plan.build_plan()["lines"]}
    cfg = load_json("voices_r3.json")
    lines = []
    for lid in IDS:
        b = base[lid]
        text = b["voice_text"]
        assert text.startswith("SEO "), text
        rest = text[len("SEO ") :]
        sch = []
        for sid, label, pre, acro, trim in SCHEMES:
            head = "SEO" if acro == "comma" else acro
            sch.append({"id": sid, "label": label, "src": f"{pre}{head} {rest}", "ref": text, "acro": "comma" if acro == "comma" else None, "prefix": pre or None, "trim": trim, "lead_ignore": False, "n_want": N_WANT, "emotion": b["schemes"][0]["emotion"]})
        lines.append({k: b[k] for k in ("id", "speaker", "npc", "face", "voice", "f0", "text", "voice_text", "current_duration_s", "dur_max", "dur_basis")} | {"kind": "lead_acronym", "max_takes": MAX_TAKES, "schemes": sch})
    return {"version": 7, "token": "SEO", "n_want": N_WANT, "prune_after_rounds": PRUNE_AFTER // 3, "dot_style": cfg.get("dot_style", "dot"), "lines": lines}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    txt = json.dumps(build_plan(), ensure_ascii=False, indent=1) + "\n"
    if a.check:
        ok = PLAN.exists() and PLAN.read_text(encoding="utf-8") == txt
        print("r7_plan.json 與重算結果" + ("一致" if ok else "不一致"))
        sys.exit(0 if ok else 1)
    PLAN.write_text(txt, encoding="utf-8")
    p = json.loads(txt)
    print(f"wrote {PLAN}：{len(p['lines'])} 句 × {len(SCHEMES)} 方案，目標 {sum(s['n_want'] for l in p['lines'] for s in l['schemes'])} 個候選")


if __name__ == "__main__":
    main()

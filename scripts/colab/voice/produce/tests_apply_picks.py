"""apply_picks.py 的本機測試（需要 ffmpeg、numpy、soundfile）：python3 tests_apply_picks.py
全部在暫存資料夾進行（假的 public／pins／pins.json／review_flags.json／候選），並在最後檢查 repo 內真正的 public/audio/voice、pins、pins.json、review_flags.json 完全沒被動到。
檢查：dry-run 不寫入；套用後的音檔／manifest（格式不變、只動選中的句子）／pin 檔（< 200KB）／pins.json（保留 _note、一筆一行）／review_flags（status、pinned）；
      keep 不動任何東西；各種錯誤（不存在的 id、候選編號、來源檔缺失、值格式錯）→ 結束碼 2 且什麼都不寫；重跑結果逐字節相同；成品響度在區間內。
"""
import hashlib, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
import apply_picks as AP  # noqa: E402
from finalize_r6 import src_mp3  # noqa: E402
from postprocess_r4 import BAND, TP_MAX, mp3_stats, to_mp3  # noqa: E402

REAL = [REPO / "public/audio/voice/manifest.json", HERE.parent / "archive" / "pins_r4-r7_old_design_voice.json", HERE / "review_flags.json"]  # 舊設計模式的 pin 已封存（2026-11-29），當 apply_picks 的測試資料
PINS_REAL = HERE.parent / "archive" / "pins_mp3_old_design_voice"


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree_hash(root):
    root = Path(root)
    return {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


real_before = {str(p): sha(p) for p in REAL} | {f"pins/{p.name}": sha(p) for p in PINS_REAL.glob("*")}
real_public_mp3_before = len(list((REPO / "public/audio/voice").rglob("*.mp3")))
bad = 0


def check(c, msg):
    global bad
    if not c:
        bad += 1
        print("FAIL", msg)


lines = {f"{l['sceneId']}/{l['key']}": l for l in json.loads((REPO / "scripts/audio/voice-lines.json").read_text(encoding="utf-8"))["lines"]}
# 第六輪已套用 19 句、第七輪待套用：A、B、C 要選「還沒被 pin、還沒套用過」的句子（B 取 needs_review 清單裡第一個還沒 pin 的），D 固定用第五輪已 pin 的 w1/784e070e9823
_pinned = {k for k in json.loads(REAL[1].read_text(encoding="utf-8")) if not k.startswith("_")}
_flags0 = json.loads(REAL[2].read_text(encoding="utf-8"))
A = "festival/87befd36491a"
B = next(x["id"] for x in _flags0["needs_review"] if x["id"] not in _pinned and x["id"] != A and x["id"] in lines and not x.get("status"))
C = next(i for i in sorted(lines) if i not in _pinned and i not in (A, B) and i.startswith("sq-m1/"))
D = "w1/784e070e9823"
td = Path(tempfile.mkdtemp(prefix="tests-apply-"))
pub, pins_dir, cand = td / "public", td / "pins", td / "cand"
pub.mkdir()
shutil.copy(REAL[0], pub / "manifest.json")
shutil.copytree(PINS_REAL, pins_dir)
shutil.copy(REAL[1], td / "pins.json")
shutil.copy(REAL[2], td / "review_flags.json")
man0 = json.loads((pub / "manifest.json").read_text(encoding="utf-8"))
# 現行成品：manifest 在、音檔先放個佔位（內容不重要），之後套用時會被覆寫
for lid in (A, B, C, D):
    (pub / lid.split("/")[0]).mkdir(exist_ok=True)
    (pub / f"{lid}.mp3").write_bytes(b"OLD")


def make_cand(lid, n, passed=True, freq=220, dur=2.5, scheme="main"):
    sc, key = lid.split("/")
    t = np.arange(int(24000 * dur)) / 24000
    wav = td / "w.wav"
    sf.write(wav, (0.25 * np.sin(2 * np.pi * freq * t) * np.hanning(len(t))).astype(np.float32), 24000)
    cid = f"c{n}"
    s_dst = cand / "_src" / sc / f"{key}__{cid}.mp3"
    src_mp3(wav, s_dst)
    dst = cand / sc / f"{key}__{cid}.mp3"
    dst.parent.mkdir(parents=True, exist_ok=True)
    to_mp3(s_dst, dst)
    return {"cand": cid, "scheme": scheme, "take": n, "passed": passed, "filler": not passed, "fails": [] if passed else ["cer"], "asr_text": f"測試{n}", "src_file": f"_src/{sc}/{key}__{cid}.mp3", "duration_s": 2.5}


for lid in (A, B, D):
    sc, key = lid.split("/")
    cs = [make_cand(lid, 1, freq=220), make_cand(lid, 2, freq=330, scheme="alt"), make_cand(lid, 3, passed=False, freq=440)]
    (cand / sc).mkdir(parents=True, exist_ok=True)
    (cand / sc / f"{key}.json").write_text(json.dumps({"id": lid, "candidates": cs}, ensure_ascii=False), encoding="utf-8")

picks = {A: "c2", B: "c1", C: "keep", D: "c2"}
(td / "picks.json").write_text(json.dumps(picks), encoding="utf-8")
ARGS = ["--picks", str(td / "picks.json"), "--cand", str(cand), "--public", str(pub), "--pins-dir", str(pins_dir), "--pins-json", str(td / "pins.json"), "--flags", str(td / "review_flags.json")]


def run(extra=(), picks_obj=None):
    if picks_obj is not None:
        (td / "picks.json").write_text(json.dumps(picks_obj), encoding="utf-8")
    r = subprocess.run([sys.executable, str(HERE / "apply_picks.py"), *ARGS, *extra], capture_output=True, text=True)
    (td / "picks.json").write_text(json.dumps(picks), encoding="utf-8")
    return r


def snapshot():
    return tree_hash(td) | {}


# ---- 1. dry-run：成功、不寫入任何檔案
snap = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
r = run(["--dry-run"])
check(r.returncode == 0 and "DRY-RUN 完成" in r.stdout, r.stdout[-600:] + r.stderr[-400:])
snap2 = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
check(snap == snap2, "dry-run 不可寫入任何檔案")
check(all(x in r.stdout for x in (A, B, C, D)) and "keep" in r.stdout, r.stdout)

# ---- 2. 套用
r = run()
check(r.returncode == 0 and "已套用" in r.stdout, r.stdout[-600:] + r.stderr[-400:])
man = json.loads((pub / "manifest.json").read_text(encoding="utf-8"))
check(man.keys() == man0.keys() and list(man) == sorted(man), "manifest 鍵集合不變且排序")
check({k for k in man if man[k] != man0[k]} <= {A, B, D}, f"只動選中的句子：{[k for k in man if man[k] != man0[k]]}")
for lid in (A, B, D):
    sc, key = lid.split("/")
    p = pub / sc / f"{key}.mp3"
    check(p.exists() and p.read_bytes() != b"OLD" and man[lid] == {"src": f"/audio/voice/{sc}/{key}.mp3", "duration": man[lid]["duration"]} and set(man[lid]) == {"src", "duration"} and man[lid]["duration"] > 0, f"{lid} 成品與 manifest")
    lu, tp = mp3_stats(p)
    check(BAND[0] <= lu <= BAND[1] and tp <= TP_MAX, f"{lid} 響度 {lu}／TP {tp}")
    pin = pins_dir / f"{sc}__{key}.mp3"
    check(pin.exists() and pin.stat().st_size < 200_000 and pin.read_bytes() == (cand / "_src" / sc / f"{key}__{picks[lid]}.mp3").read_bytes(), f"{lid} pin 檔 = 候選來源檔")
    # 成品 = 同一個 to_mp3 對 pin 檔的輸出（之後重跑量產由 finalize_produce 對 pin 檔做的轉檔會得到一樣的結果）
    again = td / "again.mp3"
    to_mp3(pin, again)
    check(again.read_bytes() == p.read_bytes(), f"{lid} 成品與 to_mp3(pin) 一致")
check((pub / f"{C}.mp3").read_bytes() == b"OLD" and man[C] == man0[C], "keep 不動音檔與 manifest")
check(not (pins_dir / f"{C.split('/')[0]}__{C.split('/')[1]}.mp3").exists(), "keep 不產生 pin")
pins_txt = (td / "pins.json").read_text(encoding="utf-8")
pins = json.loads(pins_txt)
check(pins["_note"] == json.loads(REAL[1].read_text(encoding="utf-8"))["_note"] and set(pins) == set(json.loads(REAL[1].read_text(encoding="utf-8"))) | {A, B}, f"pins.json 保留既有條目：{sorted(pins)}")
check(all(pins[l]["file"] == f"{l.split('/')[0]}__{l.split('/')[1]}.mp3" and pins[l]["round"] == 6 and pins[l]["text"] == lines[l]["voiceText"] for l in (A, B, D)) and pins[D]["scheme"] == "alt", "pins.json 新條目")
check(AP.dump_pins(json.loads(REAL[1].read_text(encoding="utf-8"))) == REAL[1].read_text(encoding="utf-8"), "dump_pins 與現有 pins.json 逐字節相同")
check(pins_txt == AP.dump_pins(pins) and pins_txt.endswith("}\n") and pins_txt.count("\n") == len(pins) + 2, "pins.json 一筆一行")
flags = json.loads((td / "review_flags.json").read_text(encoding="utf-8"))
a_ent = [x for x in flags["english_warn"] if x["id"] == A]
b_ent = [x for x in flags["needs_review"] if x["id"] == B]
check(a_ent and all(x.get("status") == "resolved_r6" and x.get("r6_pick") == "c2" for x in a_ent), f"english_warn 狀態：{a_ent}")
check(b_ent and all(x.get("status") == "resolved_r6" and x.get("r6_pick") == "c1" for x in b_ent), f"needs_review 狀態：{b_ent}")
check({x["id"] for x in flags["pinned"]} >= {A, B, D} and sum(1 for x in flags["pinned"] if x["id"] == D) == 1, "pinned 清單（既有的 D 不重複）")
check(all(len(flags[k]) == len(_flags0[k]) and all(x == y for x, y in zip(flags[k], _flags0[k]) if x["id"] not in (A, B)) for k in ("needs_review", "english_warn", "tail_la_as_le")), "沒被選的句子的條目不動（與原本逐筆相同）")
check(set(flags) == set(json.loads(REAL[2].read_text(encoding="utf-8"))), "review_flags 頂層欄位不變")

# ---- 3. 重跑結果逐字節相同（冪等）
snap3 = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
r = run()
snap4 = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
check(r.returncode == 0 and snap3 == snap4, "重跑應冪等")

# ---- 4. 錯誤：什麼都不寫、結束碼 2
def must_fail(obj, why, mutate=None):
    before = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
    undo = mutate() if mutate else None
    r = run(picks_obj=obj)
    if undo:
        undo()
    after = tree_hash(pub) | {"pins/" + k: v for k, v in tree_hash(pins_dir).items()} | {"pins.json": sha(td / "pins.json"), "flags": sha(td / "review_flags.json")}
    check(r.returncode == 2 and before == after and "驗證失敗" in r.stdout, f"{why}：rc={r.returncode} {r.stdout[-300:]}")


must_fail({A: "c2", "nope/0123456789ab": "c1"}, "不存在的 id")
must_fail({A: "c9"}, "不存在的候選編號")
must_fail({A: "c2", B: "x1"}, "值格式錯")
must_fail({A: "c2", C: "c1"}, "沒有候選清單的句子")
src_a = cand / "_src" / A.split("/")[0] / f"{A.split('/')[1]}__c2.mp3"
bak = td / "bak.mp3"


def hide():
    shutil.move(src_a, bak)
    return lambda: shutil.move(bak, src_a)


must_fail({A: "c2", B: "c1"}, "來源檔缺失（且不會只套用另一句）", hide)
must_fail([], "picks 不是物件")
# 超過 200KB 的 pin 來源
big = cand / "_src" / B.split("/")[0] / f"{B.split('/')[1]}__c1.mp3"
orig = big.read_bytes()


def make_big():
    big.write_bytes(orig + b"\0" * 210_000)
    return lambda: big.write_bytes(orig)


must_fail({B: "c1"}, "pin 超過 200KB", make_big)
# 補位（守門未過）的候選：警告但可套用
r = run(["--dry-run"], picks_obj={A: "c3"})
check(r.returncode == 0 and "守門未過" in r.stdout, r.stdout[-300:])

# ---- 5. 全部 keep：什麼都不變
before = tree_hash(pub) | {"pins.json": sha(td / "pins.json")}
r = run(picks_obj={A: "keep", B: "keep"})
check(r.returncode == 0 and before == (tree_hash(pub) | {"pins.json": sha(td / "pins.json")}), "全部 keep 不動檔案")
flags = json.loads((td / "review_flags.json").read_text(encoding="utf-8"))
check(all(x.get("status") == "resolved_r6" and x.get("r6_pick") == "c2" for x in flags["english_warn"] if x["id"] == A), "已換版的句子之後選 keep，狀態不被覆寫成 kept_r6")

# ---- 6. repo 內真正的檔案完全沒被動到
real_after = {str(p): sha(p) for p in REAL} | {f"pins/{p.name}": sha(p) for p in PINS_REAL.glob("*")}
check(real_before == real_after and real_public_mp3_before == len(list((REPO / "public/audio/voice").rglob("*.mp3"))), "repo 的 public／pins／pins.json／review_flags.json 不可被測試改動")
shutil.rmtree(td, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

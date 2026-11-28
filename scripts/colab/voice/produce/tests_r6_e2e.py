"""第六輪端到端離線測試（不需 GPU、不連 Colab）：python3 tests_r6_e2e.py
假 TTS／評測器跑完 produce_r6.run → 把 cand_wav 放成 run_r6.sh 解開後的樣子 → finalize_r6.py（WAV → 候選 mp3＋_src）→ build_page_r6.py（單檔試聽頁）→ apply_picks.py --dry-run（用範例 picks）。
全部在暫存資料夾，不碰 repo 的 public。
"""
import json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / ".." / "r3"))
import produce_r6 as P  # noqa: E402
from r3_common import load_json  # noqa: E402
from r6_fakes import FakeEval, FakeTTS  # noqa: E402

bad = 0


def check(c, msg):
    global bad
    if not c:
        bad += 1
        print("FAIL", msg)


plan = json.loads((HERE / "r6_plan.json").read_text(encoding="utf-8"))
cfg = load_json("voices_r3.json")
td = Path(tempfile.mkdtemp(prefix="tests-r6-e2e-"))
vm_out = td / "vm"
P.run(plan, json.loads(json.dumps(cfg)), FakeTTS(), FakeEval(), str(vm_out), 12, max_min=60, stop_file="/nonexistent")
work = td / "work"
(work / "raw").mkdir(parents=True)
shutil.copytree(vm_out / "cand_wav", work / "raw" / "cand_wav")
shutil.copy(vm_out / "report.json", work / "report.json")
out = td / "out"
r = subprocess.run([sys.executable, str(HERE / "finalize_r6.py"), "--work", str(work), "--out", str(out), "--hardware", "FAKE", "--cu-base", "100", "--cu-used", "1.0"], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-800:])
summ = json.loads((out / "finalize_summary.json").read_text(encoding="utf-8"))
check(summ["candidates_total"] == 83 and summ["passed_total"] == 83 and summ["filler_total"] == 0 and summ["out_of_band"] == [] and summ["style"] == "comma" and summ["cu_used"] == 1.0, {k: v for k, v in summ.items() if k != "lines"})
sidecars = sorted((out / "cand").glob("*/*.json"))
check(len(sidecars) == 22, f"22 句各一份候選清單：{len(sidecars)}")
for jp in sidecars:
    d = json.loads(jp.read_text(encoding="utf-8"))
    sc, key = d["id"].split("/")
    cs = d["candidates"]
    check([c["cand"] for c in cs] == [f"c{i}" for i in range(1, len(cs) + 1)], f"{d['id']} 編號連續")
    for c in cs:
        check((out / "cand" / sc / f"{key}__{c['cand']}.mp3").exists() and (out / "cand" / c["src_file"]).stat().st_size < 200_000 and c["dur_ok"], f"{d['id']}/{c['cand']} 檔案與時長")
# 試聽頁
r = subprocess.run([sys.executable, str(HERE / "build_page_r6.py"), "--cand", str(out / "cand"), "--out", str(out)], capture_output=True, text=True)
check(r.returncode == 0, r.stdout[-500:] + r.stderr[-800:])
page = (out / "index.html").read_text(encoding="utf-8")
check(len(page.encode()) < 6_000_000, f"頁面大小 {len(page) / 1e6:.2f} MB")
check(not re.findall(r'(?:src|href)="(?!data:|#)[^"]*"', page), "沒有相對路徑")
check(page.count("<audio") == 22 + 83, f"audio 數：{page.count('<audio')}（22 現行 + 83 候選）")
check(all(x in page for x in ("現行", "送進 TTS：", "情緒指令：", "產生 picks.json", "S、E、O（頓號）")) and page.count('value="keep"') == 22, "頁面內容")
# apply dry-run（範例 picks）
ids = [l["id"] for l in plan["lines"]]
picks = {ids[0]: "c1", ids[1]: "c2", ids[2]: "keep", ids[-1]: "c3"}
(td / "picks.json").write_text(json.dumps(picks), encoding="utf-8")
real = {p: p.read_bytes() for p in (REPO / "public/audio/voice/manifest.json", HERE / "pins.json", HERE / "review_flags.json")}
r = subprocess.run([sys.executable, str(HERE / "apply_picks.py"), "--picks", str(td / "picks.json"), "--cand", str(out / "cand"), "--dry-run"], capture_output=True, text=True)  # 用 repo 的預設路徑 → dry-run 不可寫入
check(r.returncode == 0 and "DRY-RUN 完成" in r.stdout and "換版 3、保留 1" in r.stdout, r.stdout[-600:] + r.stderr[-400:])
check(all(p.read_bytes() == b for p, b in real.items()), "dry-run 沒動 repo")
shutil.rmtree(td, ignore_errors=True)
print("OK" if not bad else f"{bad} 個失敗")
sys.exit(1 if bad else 0)

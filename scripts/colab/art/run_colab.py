#!/usr/bin/env python3
"""Colab 重繪 driver（本機執行）。

子命令：
  run   等 GPU 空出 → 開自己的 session → 上傳 prep／腳本／tasks → 生成 → 下載結果 → （預設）停機
  stop  停掉指定的自己 session
範例：
  python3 scripts/colab/art/run_colab.py run --work /tmp/seo-journey-art/kuro/work --tasks tasks_r1.json \
      --session kuro-redraw --config /tmp/seo-journey-art/kuro/colab-kuro.json --keep
  python3 scripts/colab/art/run_colab.py run ... --resume --tasks tasks_r2.json   # 沿用已開的 session，跑第二批
  python3 scripts/colab/art/run_colab.py stop --session kuro-redraw --config ...

規則：同一帳號同時只能占一台 GPU。--wait-minutes 內每 60 秒查一次 `colab sessions`，等不到就以退出碼 42 結束（不要「之後再試」）。
只 stop 自己的 session；EXIT 時若沒有 --keep 一定 stop。
CU 以「拿到 VM 的那一刻」的餘額起算。
"""
import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def sh(args, timeout=120, check=True):
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if check:
            raise
        return 124, "TIMEOUT"
    out = (p.stdout or "") + (p.stderr or "")
    if check and p.returncode != 0:
        raise RuntimeError(f"failed ({p.returncode}): {' '.join(args)}\n{out}")
    return p.returncode, out


def balance():
    _, out = sh(["colab", "usage"], timeout=40, check=False)
    m = re.search(r"balance:\s*([\d.]+)", out)
    return float(m.group(1)) if m else None, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "stop"])
    ap.add_argument("--work")
    ap.add_argument("--tasks", default="tasks.json", help="work 目錄內的 tasks 檔名")
    ap.add_argument("--session", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--gpus", default="L4,A100,T4")
    ap.add_argument("--wait-minutes", type=int, default=60)
    ap.add_argument("--resume", action="store_true", help="沿用已存在的 session（不重開）")
    ap.add_argument("--keep", action="store_true", help="跑完不停機（第二批還要跑時用；最後一批務必不加）")
    ap.add_argument("--cu-base", type=float, help="手動指定起算餘額（中途接手時）")
    ap.add_argument("--exec-timeout", type=int, default=900)
    a = ap.parse_args()
    colab = ["colab", "--config", a.config]

    if a.cmd == "stop":
        sh(colab + ["stop", "-s", a.session], timeout=60, check=False)
        print(sh(["colab", "sessions"], timeout=40, check=False)[1].strip())
        return

    work = os.path.abspath(a.work)
    tasks_local = os.path.join(work, a.tasks)
    created = False
    try:
        if not a.resume:
            for i in range(a.wait_minutes):
                _, out = sh(["colab", "sessions"], timeout=40, check=False)
                print(f"[{time.strftime('%H:%M:%S')}] poll {i + 1}/{a.wait_minutes}: {out.strip().replace(chr(10), ' | ')}", flush=True)
                if "No active sessions" in out:
                    break
                if i == a.wait_minutes - 1:
                    print("TIMEOUT: 別人的 session 一直占著 GPU", flush=True)
                    sys.exit(42)
                time.sleep(60)
            ok = False
            for gpu in a.gpus.split(","):
                for attempt in range(2):
                    rc, out = sh(colab + ["new", "-s", a.session, "--gpu", gpu], timeout=180, check=False)
                    print(f"new --gpu {gpu} (try {attempt + 1}): rc={rc} {out.strip()[-200:]}", flush=True)
                    if rc == 0:
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                print("FAILED: 三種 GPU 都開不起來", flush=True)
                sys.exit(1)
            created = True
        bal0, _ = balance()
        if a.cu_base is not None:
            bal0 = a.cu_base
        print(f"=== CU 起算餘額（拿到 VM 當下）: {bal0} ===", flush=True)

        def ex(f, t=a.exec_timeout, tries=3):
            # colab exec 偶爾無限期不返回：每次硬逾時，最多重試 tries 次（VM 端指令都是可重複執行的）
            for k in range(tries):
                try:
                    return sh(colab + ["exec", "-s", a.session, "--timeout", str(t), "-f", f], timeout=t + 30)
                except subprocess.TimeoutExpired:
                    print(f"exec 逾時（第 {k + 1}/{tries} 次）：{os.path.basename(f)}", flush=True)
            raise RuntimeError(f"exec 連續逾時：{f}")

        setup = os.path.join(work, "_vm_setup.py")
        open(setup, "w").write(
            "import os, tarfile, subprocess, sys, importlib\n"
            "os.makedirs('/content/art_work', exist_ok=True)\n"
            "need=[]\n"
            "for p in ['diffusers','transformers','accelerate','safetensors','PIL']:\n"
            "    try: importlib.import_module(p)\n"
            "    except ImportError: need.append('pillow' if p=='PIL' else p)\n"
            "if need: subprocess.check_call([sys.executable,'-m','pip','install','-q']+need)\n"
            "import torch, diffusers; print('VM READY', torch.__version__, diffusers.__version__, flush=True)\n")
        print(ex(setup, 300)[1].strip(), flush=True)
        for loc, rem in ((os.path.join(work, "prep.tar.gz"), "/content/art_work/prep.tar.gz"),
                         (os.path.join(HERE, "colab_inpaint.py"), "/content/art_work/colab_inpaint.py"),
                         (tasks_local, "/content/art_work/tasks.json")):
            sh(colab + ["upload", "-s", a.session, loc, rem], timeout=180)
        unpack = os.path.join(work, "_vm_unpack.py")
        open(unpack, "w").write(
            "import tarfile\nwith tarfile.open('/content/art_work/prep.tar.gz') as tf: tf.extractall('/content/art_work')\nprint('unpacked')\n")
        ex(unpack, 120)

        done = False
        for attempt in range(4):  # 每次 exec 有逾時；腳本會略過已完成的輸出，所以可續跑
            proc = subprocess.Popen(colab + ["exec", "-s", a.session, "--timeout", str(a.exec_timeout), "-f",
                                             os.path.join(HERE, "colab_inpaint.py")],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            lines = []
            deadline = time.time() + a.exec_timeout + 60
            for line in proc.stdout:
                print(line, end="", flush=True)
                lines.append(line)
                if time.time() > deadline:
                    proc.kill()
                    break
            proc.wait(timeout=60)
            text = "".join(lines)
            if "ALL DONE" in text:
                done = True
                break
            if "Traceback" in text or "ValueError" in text:
                raise RuntimeError("colab_inpaint.py 失敗，請看上方輸出")
            print(f"--- pass {attempt + 1} 未完成，續跑 ---", flush=True)
        if not done:
            raise RuntimeError("4 輪仍未完成")
        tag = os.path.splitext(a.tasks)[0]
        out_tar = os.path.join(work, f"{tag}_out.tar.gz")
        sh(colab + ["download", "-s", a.session, "/content/art_out.tar.gz", out_tar], timeout=240)
        print(f"downloaded -> {out_tar}", flush=True)
        bal1, _ = balance()
        if bal0 is not None and bal1 is not None:
            print(f"=== 本批 CU：{bal0:.2f} -> {bal1:.2f} = {bal0 - bal1:.2f} ===", flush=True)
    finally:
        if not a.keep:
            print(f"stop 自己的 session {a.session}", flush=True)
            sh(colab + ["stop", "-s", a.session], timeout=60, check=False)
            print(sh(["colab", "sessions"], timeout=40, check=False)[1].strip(), flush=True)
            print(sh(["colab", "usage"], timeout=40, check=False)[1].strip(), flush=True)


if __name__ == "__main__":
    main()

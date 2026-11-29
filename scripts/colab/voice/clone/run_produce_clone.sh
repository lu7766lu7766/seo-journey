#!/usr/bin/env bash
# 複製模式全量量產 driver（第二階段）：採用 Gemini 挑選（參考沒換的 6 個聲音）→ 打包上傳 → 建 L4（取不到依序換 A100、T4）→ 環境準備（含 Whisper、CAM++）→ VM 背景量產（produce_clone.py：每句 3+ 候選、守門、選最佳）
# → 本機增量下載（每個 chunk 一個 pack）→ 停 VM → finalize（mp3、manifest）→ 一致性驗收（accept_clone.py）。
#
# 用法：PRODUCE_ENGINE=clone scripts/colab/voice/produce/run_produce.sh [輸出根目錄=/tmp/seo-journey-audio]   （run_produce.sh 會轉到這支）
#      或直接 scripts/colab/voice/clone/run_produce_clone.sh [輸出根目錄]
# 環境變數：
#   CU_BUDGET           CU 預算（預設 3.0；以 `colab usage` 的餘額差計，**從拿到 VM 的那一刻起算**，不含等 GPU 名額時別人 session 的消耗）。預估會超出就停在可續跑的狀態（VM 停止、已下載的 chunk 保留），之後重跑本腳本續跑
#   PRODUCE_CHUNK       每個 chunk 的句數（預設 36；同聲音排在一起）
#   PRODUCE_BATCH       同聲音同溫度一批的句數（預設 16，OOM 自動折半）
#   MAX_TAKES           每句最多幾個候選（預設 6：先 3 個，沒過再補抽）
#   PRODUCE_LIMIT       只做前 N 句（除錯用）；PRODUCE_SMOKE=1：只做 smoke 36 句（每個聲音幾句，驗證 VM 端流程；輸出到 <WORK>-smoke，不動 public）
#   PILOT_WORK          第一階段試產輸出（取 Gemini 挑選用；預設 <輸出根目錄>/voice-clone-pilot/work/clone_pilot）；SKIP_PICKS=1 不採用 Gemini 挑選（全部重新生成）
#   PUBLIC_VOICE_DIR    最終 MP3 與 manifest 位置（預設 <repo>/public/audio/voice）
#   REFRESH_LINES=0     不重產 scripts/audio/voice-lines.json
#   REUSE=1             重用自己已存在的 session（跳過上傳與環境準備；續跑同一台 VM 用）
#   POLL_S（60）、STALE_MIN（10）、PROGRESS_EVERY_MIN（15）、COLAB_GPU_FALLBACK（L4,A100,T4；T4 自動 fp16）、PYTHON（本機 python，需 numpy、soundfile、opencc、pypinyin）
# 斷點續跑：本機 <WORK>/raw/wav/**.json（status=done／needs_review）就是「已完成」的記錄；VM 被回收或中途失敗後直接重跑本腳本，已完成的句子以 done.json 傳給 VM 跳過，最多損失一個 chunk。
# 不需要 Hugging Face token（Qwen3-TTS-Base、Whisper、Paraformer、SenseVoice、CAM++、WavLM 皆公開）；本腳本不讀、不傳任何 token。
# 規則：只 stop 自己建立的 session（獨立 --config 檔）；結束一定 stop 並列出剩餘 session；腳本結束時沒有任何背景程序。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VOICE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
R3_DIR="${VOICE_DIR}/r3"
PRODUCE_DIR="${VOICE_DIR}/produce"
REPO="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
OUT_BASE="${1:-/tmp/seo-journey-audio}"
SMOKE="${PRODUCE_SMOKE:-0}"
WORK="${OUT_BASE}/voice-produce-clone$([ "${SMOKE}" = 1 ] && echo -smoke || true)"
PUBLIC="${PUBLIC_VOICE_DIR:-$([ "${SMOKE}" = 1 ] && echo "${WORK}/public-voice" || echo "${REPO}/public/audio/voice")}"
CU_BUDGET="${CU_BUDGET:-3.0}"
PRODUCE_CHUNK="${PRODUCE_CHUNK:-36}"
PRODUCE_BATCH="${PRODUCE_BATCH:-16}"
MAX_TAKES="${MAX_TAKES:-6}"
POLL_S="${POLL_S:-60}"
STALE_MIN="${STALE_MIN:-10}"
PROGRESS_EVERY_MIN="${PROGRESS_EVERY_MIN:-15}"
PY="${PYTHON:-python3}"
PILOT_WORK="${PILOT_WORK:-${OUT_BASE}/voice-clone-pilot/work/clone_pilot}"
export COLAB_GPU_FALLBACK="${COLAB_GPU_FALLBACK:-L4,A100,T4}"
COLAB_CFG="${COLAB_CFG:-${OUT_BASE}/colab-voice-produce-clone.json}"
SESSION_NAME="${SESSION_NAME:-voice-produce-clone}"
mkdir -p "${WORK}/raw" "${WORK}/packs" "${WORK}/meta"

if [ "${REFRESH_LINES:-1}" = "1" ]; then
  echo "=== 重產 voice-lines.json（以目前劇本為準）==="
  (cd "${REPO}" && node scripts/list-voice-lines.mjs --quiet)
fi
LINES_JSON="${REPO}/scripts/audio/voice-lines.json"

# ---------------------------------------------------------------- 採用 Gemini 挑選（參考沒換的聲音）
if [ "${SKIP_PICKS:-0}" != "1" ] && [ "${SMOKE}" != "1" ]; then
  echo "=== 採用 Gemini 挑選（試產 c0／c1／c2 → 裁吸氣 → raw/wav）==="
  "${PY}" "${SCRIPT_DIR}/adopt_gemini_picks.py" --pilot "${PILOT_WORK}" --picks "$(dirname "$(dirname "${PILOT_WORK}")")/gemini_picks.json" --raw "${WORK}/raw" --lines "${LINES_JSON}"
fi

echo "=== 本機已完成清單 ==="
"${PY}" - "${WORK}/raw" "${WORK}/meta/done.json" <<'PYEOF'
import glob, json, os, sys
raw, out = sys.argv[1:3]
ids = []
for p in glob.glob(os.path.join(raw, "wav", "*", "*.json")):
    m = json.load(open(p, encoding="utf-8"))
    if m.get("status") in ("done", "needs_review") and os.path.exists(p[:-5] + ".wav"):
        ids.append(m["id"])
json.dump(sorted(ids), open(out, "w"))
print(f"本機已有 {len(ids)} 句完成（續跑時會跳過）")
PYEOF

# ---------------------------------------------------------------- 打包（程式、設定、參考音檔 → 單一 bundle.tar）
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
for f in "${R3_DIR}/r3_common.py" "${R3_DIR}/voices_r3.json" "${R3_DIR}/asr_equiv.json" "${PRODUCE_DIR}/emotion.py" "${PRODUCE_DIR}/emotion_map.json" "${PRODUCE_DIR}/speaker_map.json" "${PRODUCE_DIR}/produce.py" \
         "${SCRIPT_DIR}/clone_engine.py" "${SCRIPT_DIR}/spk_embed.py" "${SCRIPT_DIR}/breath.py" "${SCRIPT_DIR}/pilot_clone.py" "${SCRIPT_DIR}/produce_clone.py" "${SCRIPT_DIR}/setup_vm_clone.py" "${SCRIPT_DIR}/refs.json" "${SCRIPT_DIR}/voices_clone.json"; do
  cp "${f}" "${STAGE}/"
done
cp "${LINES_JSON}" "${STAGE}/voice-lines.json"
mkdir -p "${STAGE}/refs" && cp "${SCRIPT_DIR}/refs/"*.flac "${STAGE}/refs/"
if [ "${SMOKE}" = 1 ]; then "${PY}" - "${SCRIPT_DIR}/pilot_plan.json" "${STAGE}/ids.json" <<'PYEOF'
import json, sys
plan = json.load(open(sys.argv[1], encoding="utf-8"))
per, ids = {}, []
for l in plan["lines"]:  # 每個聲音 4 句（共 32 句）：驗證 VM 端流程用
    if per.get(l["voice"], 0) < 4:
        per[l["voice"]] = per.get(l["voice"], 0) + 1
        ids.append(l["id"])
json.dump(ids, open(sys.argv[2], "w"))
print("smoke ids", len(ids))
PYEOF
fi
cp "${WORK}/meta/done.json" "${STAGE}/done.json"
tar -cf "${WORK}/bundle.tar" -C "${STAGE}" .
echo "bundle.tar：$(du -h "${WORK}/bundle.tar" | cut -f1)"
if [ "${DRY_RUN:-0}" = "1" ]; then tar -tf "${WORK}/bundle.tar" | sort | head -60; echo "DRY_RUN：不開 VM，結束"; exit 0; fi

# ---------------------------------------------------------------- Colab
# shellcheck source=../r3/colab_session.sh
source "${R3_DIR}/colab_session.sh"
trap 'session_cleanup; rm -rf "${STAGE}"' EXIT
cu_balance() { colab usage 2>/dev/null | sed -n 's/.*Current balance: \([0-9.]*\).*/\1/p' | head -n 1; }
CU_BASE="${CU_BASE_OVERRIDE:-$(cu_balance)}"
cu_used() { python3 -c "import sys;print(round(max(0.0, float('${CU_BASE}') - float(sys.argv[1] or '${CU_BASE}')), 3))" "$(cu_balance || true)"; }

echo "=== 既有 session（不屬於本腳本的不會被動到；帳號同時只能一台 GPU）==="; colab sessions || true
session_up
echo "實際取得的卡型：${GPU_ACTUAL}"; echo "${GPU_ACTUAL}" > "${WORK}/meta/hardware.txt"
# CU 用量從「拿到 VM 的那一刻」起算（等名額時別人的 session 也在扣餘額，不能算在這裡）
if [ -z "${CU_BASE_OVERRIDE:-}" ]; then CU_BASE="$(cu_balance)"; fi
echo "CU 起算餘額：${CU_BASE}（預算 ${CU_BUDGET}）"; echo "${CU_BASE}" > "${WORK}/meta/cu_base.txt"

if [ "${REUSE:-0}" != "1" ]; then
  echo "=== 上傳並解開 bundle ==="
  C upload -s "${SESSION_NAME}" "${WORK}/bundle.tar" /content/bundle.tar
  UNPACK_PY="$(mktemp)"
  cat > "${UNPACK_PY}" <<'PYEOF'
import os, tarfile
for p in ("/content/STOP",):
    if os.path.exists(p): os.remove(p)
with tarfile.open("/content/bundle.tar") as t: t.extractall("/content", filter="data") if hasattr(tarfile, "data_filter") else t.extractall("/content")
print("bundle ok", len(os.listdir("/content")), "items")
PYEOF
  C exec -s "${SESSION_NAME}" -f "${UNPACK_PY}"; rm -f "${UNPACK_PY}"
  echo "=== 環境準備（含 Whisper、CAM++ 試跑）==="
  C exec -s "${SESSION_NAME}" --timeout 2400 --env "SETUP_WHISPER=1" -f "${SCRIPT_DIR}/setup_vm_clone.py" 2>&1 | tee "${WORK}/setup.out"
  if ! grep -q '^SETUP_DONE' "${WORK}/setup.out"; then echo "環境準備沒有完成（見 ${WORK}/setup.out）：中止"; exit 3; fi
  if ! grep -Eq '"extra_encoders": \[[^]]*"campplus"' "${WORK}/setup.out"; then echo "CAM++ 載入失敗（量產的主說話人編碼器）：中止（見 ${WORK}/setup.out）"; exit 4; fi
  echo "CU 已用（環境準備後）：$(cu_used)"
else
  echo "REUSE=1：沿用既有 VM；只更新 done.json"
  C upload -s "${SESSION_NAME}" "${WORK}/meta/done.json" /content/done.json
fi

echo "=== 啟動量產 ==="
RESET_PY="$(mktemp)"
cat > "${RESET_PY}" <<'PYEOF'
# 新一輪啟動前清掉舊的 progress／packs／report（state.json 與 wav 保留，供同一個 VM 續跑）
import glob, os
os.makedirs("/content/produce_out/packs", exist_ok=True)
for p in glob.glob("/content/produce_out/packs/*") + ["/content/produce_out/progress.json", "/content/produce_out/report.json"]:
    if os.path.exists(p): os.remove(p)
print("reset ok")
PYEOF
C exec -s "${SESSION_NAME}" -f "${RESET_PY}"; rm -f "${RESET_PY}"
extra=("PRODUCE_CHUNK=${PRODUCE_CHUNK}" "PRODUCE_BATCH=${PRODUCE_BATCH}" "MAX_TAKES=${MAX_TAKES}")
[ -n "${PRODUCE_LIMIT:-}" ] && extra+=("PRODUCE_LIMIT=${PRODUCE_LIMIT}")
vm_launch produce_clone.py /content/produce.log "${extra[@]}"

POLL_PY="$(mktemp)"
cat > "${POLL_PY}" <<'PYEOF'
import json, os, subprocess, time
p = "/content/produce_out/progress.json"
d = json.load(open(p)) if os.path.exists(p) else {}
d["age_s"] = round(time.time() - d["updated"], 1) if d.get("updated") else None
d["alive"] = subprocess.run("pgrep -f '[p]ython3 produce_clone.py' >/dev/null", shell=True).returncode == 0
d["log_tail"] = subprocess.run("tail -n 2 /content/produce.log", shell=True, capture_output=True, text=True).stdout.strip()[-300:]
print("PROGRESS_JSON " + json.dumps(d, ensure_ascii=False))
PYEOF
PARSE_PY="$(mktemp)"
cat > "${PARSE_PY}" <<'PYEOF'
# 讀 PROGRESS_JSON 行：stdout 第一行 STATUS，第二行 STATS，其餘每行一個要下載的新 pack
import json, sys
done = set(open(sys.argv[1]).read().split()) if len(sys.argv) > 1 else set()
line = next((l for l in sys.stdin.read().splitlines() if l.startswith("PROGRESS_JSON ")), None)
if not line:
    print("STATUS unknown"); sys.exit(0)
d = json.loads(line[len("PROGRESS_JSON "):])
state = "error" if d.get("error") else "finished" if d.get("finished") else "dead" if (not d.get("alive") and (d.get("age_s") or 0) > float(sys.argv[2]) * 60) else "running"
print(f"STATUS {state} | {d.get('phase')} chunk {d.get('chunks_done')}/{d.get('chunks_total')} 通過 {d.get('done_this_run')} needs_review {d.get('failed_this_run')} take {d.get('takes')} 距上次更新 {d.get('age_s')}s | {d.get('log_tail', '').splitlines()[-1] if d.get('log_tail') else ''}"[:260])
print("STATS " + json.dumps({k: d.get(k) for k in ("todo_at_start", "done_this_run", "failed_this_run", "takes", "started", "updated", "chunks_done", "chunks_total", "phase")}))
for p in d.get("packs", []):
    if p not in done: print(p)
PYEOF
RUN_ID="$(date +%Y%m%d-%H%M%S)"; : > "${WORK}/meta/stats.txt"
PACK_DIR="${WORK}/packs/${RUN_ID}"; mkdir -p "${PACK_DIR}"
GOT="${WORK}/meta/got-${RUN_ID}.txt"; : > "${GOT}"

fetch_packs() {  # $1 = 輪詢輸出；下載尚未取得的 pack 並解壓到 raw/
  local out="$1" status
  status="$(printf '%s\n' "${out}" | python3 "${PARSE_PY}" "${GOT}" "${STALE_MIN}")"
  echo "$(date +%H:%M:%S) $(printf '%s\n' "${status}" | head -n 1)"
  printf '%s\n' "${status}" | sed -n '2p' > "${WORK}/meta/stats.txt"
  printf '%s\n' "${status}" | tail -n +3 | while read -r pk; do
    [ -z "${pk}" ] && continue
    Ct 600 download -s "${SESSION_NAME}" "/content/produce_out/packs/${pk}" "${PACK_DIR}/${pk}" || continue
    tar -xf "${PACK_DIR}/${pk}" -C "${WORK}/raw" && echo "${pk}" >> "${GOT}"
    echo "  已下載並解壓 ${pk}"
  done
  printf '%s\n' "${status}" | head -n 1 | awk '{print $2}'
}

PROG_PY="$(mktemp)"
cat > "${PROG_PY}" <<'PYEOF'
# 一行進度＋CU 預估。stdin 的 STATS 行 + argv：預先已完成句數、CU 起算餘額、目前餘額、預算、chunk 句數、模式（progress|check）。
# check 模式：預估會超出預算就印 OVER（driver 會停在可續跑的狀態），否則印 OK。
import json, sys
line = next((l for l in sys.stdin.read().splitlines() if l.startswith("STATS ")), None)
pre, base, now, budget, chunk, mode = int(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
d = json.loads(line[6:]) if line else {}
todo, ok, bad = d.get("todo_at_start") or 0, d.get("done_this_run") or 0, d.get("failed_this_run") or 0
fin = ok + bad
used = max(0.0, base - now)
SETUP_CU = 0.3  # 開機＋環境準備＋載入模型（含 Whisper）
per = max(0.0, used - SETUP_CU) / fin if fin >= chunk else None
remain = max(0, todo - fin)
proj = used + per * remain if per is not None else None
elapsed_min = ((d.get("updated") or 0) - (d.get("started") or 0)) / 60 if d.get("started") else 0
eta = (elapsed_min / fin * remain) if fin >= chunk and elapsed_min else None
if mode == "progress":
    print(f"PROGRESS {pre + fin}/{pre + todo} 句已處理（本次通過 {ok}、needs_review {bad}；{d.get('takes') or 0} 個 take）｜CU 已用 {used:.2f}／預算 {budget:g}" + (f"｜預估總用量 {proj:.2f}" if proj is not None else "") + (f"｜預估剩餘 {eta:.0f} 分鐘" if eta is not None else "｜（樣本不足，尚無預估）"))
else:
    print("OVER" if (used >= budget - 0.12 or (proj is not None and proj > budget)) else "OK")
PYEOF
PRE_DONE="$(python3 -c "import json;print(len(json.load(open('${WORK}/meta/done.json'))))")"
last_prog="$(date +%s)"; last_chk="$(date +%s)"
progress_line() { cat "${WORK}/meta/stats.txt" 2>/dev/null | python3 "${PROG_PY}" "${PRE_DONE}" "${CU_BASE}" "$(cu_balance || echo "${CU_BASE}")" "${CU_BUDGET}" "${PRODUCE_CHUNK}" progress; }

echo "=== 輪詢並增量下載（每 ${POLL_S} 秒；每 ${PROGRESS_EVERY_MIN} 分鐘印一行進度）==="
FINAL=""
while true; do
  sleep "${POLL_S}"
  OUT_TXT="$(Ct 90 exec -s "${SESSION_NAME}" --timeout 60 -f "${POLL_PY}" 2>&1 || true)"
  state="$(fetch_packs "${OUT_TXT}" | tee /dev/stderr | tail -n 1)"
  now_s="$(date +%s)"
  if [ $((now_s - last_prog)) -ge $((PROGRESS_EVERY_MIN * 60)) ]; then progress_line || true; last_prog="${now_s}"; fi
  if [ $((now_s - last_chk)) -ge 180 ] && [ -s "${WORK}/meta/stats.txt" ]; then
    last_chk="${now_s}"
    over="$(cat "${WORK}/meta/stats.txt" | python3 "${PROG_PY}" "${PRE_DONE}" "${CU_BASE}" "$(cu_balance || echo "${CU_BASE}")" "${CU_BUDGET}" "${PRODUCE_CHUNK}" check || echo OK)"
    if [ "${over}" = OVER ]; then echo "!!! CU 預估會超出預算 ${CU_BUDGET}：停在可續跑的狀態"; progress_line || true; FINAL=budget; break; fi
  fi
  case "${state}" in
    finished) FINAL=ok; break ;;
    error|dead) FINAL="${state}"; break ;;
  esac
done
progress_line || true; rm -f "${PROG_PY}"

echo "=== 取回報告與 log ==="
OUT_TXT="$(Ct 90 exec -s "${SESSION_NAME}" --timeout 60 -f "${POLL_PY}" 2>&1 || true)"; fetch_packs "${OUT_TXT}" >/dev/null || true
for f in report progress anchors; do
  ext=json; [ "${f}" = anchors ] && ext=npz
  Ct 300 download -s "${SESSION_NAME}" "/content/produce_out/${f}.${ext}" "${WORK}/${f}.${ext}" || true
done
Ct 300 download -s "${SESSION_NAME}" /content/produce.log "${WORK}/produce.log" || true
Ct 300 download -s "${SESSION_NAME}" /content/setup_report.json "${WORK}/setup_report.json" || true
rm -f "${POLL_PY}" "${PARSE_PY}"

echo "=== 停止自己的 Colab VM ==="
C stop -s "${SESSION_NAME}"
trap 'rm -rf "${STAGE}"' EXIT
colab sessions; colab usage
CU_USED="$(cu_used)"; echo "${CU_USED}" > "${WORK}/meta/cu_used.txt"
echo "CU 本次已用：${CU_USED}（預算 ${CU_BUDGET}；結束狀態 ${FINAL}）"
if [ "${FINAL}" = "budget" ]; then echo "CU 預算（${CU_BUDGET}）預估會超出而停止；已下載的句子保留，再跑一次本腳本即可續跑"; fi
if [ "${FINAL}" != "ok" ]; then echo "VM 端生成未正常結束（${FINAL}），見 ${WORK}/produce.log；已完成的句子已下載，修好後重跑本腳本即可續跑"; fi

echo "=== 本機：MP3 後處理、manifest、一致性驗收 ==="
"${PY}" "${PRODUCE_DIR}/finalize_produce.py" --no-pins --hardware "$(cat "${WORK}/meta/hardware.txt" 2>/dev/null || true)" --raw "${WORK}/raw" --public "${PUBLIC}" --lines "${LINES_JSON}" --summary "${WORK}/finalize_summary.json" --flags-out "${WORK}/review_flags.json"
"${PY}" "${SCRIPT_DIR}/accept_clone.py" --raw "${WORK}/raw" --anchors "${WORK}/anchors.npz" --lines "${LINES_JSON}" --summary "${WORK}/finalize_summary.json" --flags "${WORK}/review_flags.json" --report "${WORK}/report.json" --out "${WORK}/acceptance.json" --cu-used "${CU_USED}" || true
echo "完成：${PUBLIC}（報告 ${WORK}/report.json、${WORK}/finalize_summary.json、${WORK}/acceptance.json）"
[ "${FINAL}" = "ok" ]

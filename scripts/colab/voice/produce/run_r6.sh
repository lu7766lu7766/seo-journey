#!/usr/bin/env bash
# 第六輪補抽 driver：建 L4（取不到依序換 A100、T4）→ 環境準備 → 上傳 → VM 背景生成（produce_r6.py）→ 本機增量下載 → 停 VM → finalize_r6.py 轉候選 mp3。
#
# 用法：scripts/colab/voice/produce/run_r6.sh [輸出根目錄=/tmp/seo-journey-audio]
# 環境變數：
#   CU_BUDGET        CU 預算（預設 1.2，以 `colab usage` 的餘額差計）。已用量 ≥ 預算 − 0.12 就在 VM 放 STOP 檔，VM 在目前這批結束後收尾（補位、打包）；≥ 預算立刻收工
#   R6_MAX_MIN       VM 端生成階段的時間上限分鐘（預設 16；L4 約 2.3 CU/小時，環境準備與載入模型另約 0.3 CU）
#   COLAB_GPU_FALLBACK  卡型順序（預設 L4,A100,T4）
#   POLL_S           輪詢間隔（預設 45 秒）
#   PYTHON           本機 python（r6_plan.py --check 需要 numpy、opencc、pypinyin；預設 python3）
#   TOPUP=1          補抽模式：上傳 r6_topup_plan.json（只補第一次湊不滿的方案、固定縮寫樣式）；報告檔加 _topup 後綴，不覆蓋第一次的 report.json／cu_base.txt；不做 finalize
#   SKIP_FINALIZE=1  只生成與下載，不做本機轉檔
# 不需要 Hugging Face token：所用模型（Qwen3-TTS、Paraformer、SenseVoice、Whisper、WavLM）皆公開。
# 規則：只 stop 自己建立的 session（獨立 --config 檔）；結束一定 stop 並列出剩餘 session；腳本結束時沒有任何背景程序。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
R3_DIR="${SCRIPT_DIR}/../r3"
REPO="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
OUT_BASE="${1:-/tmp/seo-journey-audio}"
WORK="${OUT_BASE}/voice-r6/work"
CU_BUDGET="${CU_BUDGET:-1.2}"
R6_MAX_MIN="${R6_MAX_MIN:-16}"
POLL_S="${POLL_S:-45}"
STALE_MIN="${STALE_MIN:-10}"
export COLAB_GPU_FALLBACK="${COLAB_GPU_FALLBACK:-L4,A100,T4}"
COLAB_CFG="${COLAB_CFG:-${OUT_BASE}/colab-voice-r6.json}"
SESSION_NAME="${SESSION_NAME:-voice-r6}"
TAG=""; PLAN_SRC="${SCRIPT_DIR}/r6_plan.json"; if [ "${TOPUP:-0}" = 1 ]; then TAG="_topup"; PLAN_SRC="${SCRIPT_DIR}/r6_topup_plan.json"; SKIP_FINALIZE=1; fi
mkdir -p "${WORK}/raw" "${WORK}/packs" "${WORK}/meta"
# shellcheck source=../r3/colab_session.sh
source "${R3_DIR}/colab_session.sh"
trap session_cleanup EXIT
[ -z "${PACK_ASR_CACHE:-}" ] && PACK_ASR_CACHE=0

cu_balance() { colab usage 2>/dev/null | sed -n 's/.*Current balance: \([0-9.]*\).*/\1/p' | head -n 1; }
CU_BASE="$(cu_balance)"; echo "CU 起始餘額：${CU_BASE}（預算 ${CU_BUDGET}）"; echo "${CU_BASE}" > "${WORK}/meta/cu_base${TAG}.txt"
cu_used() { python3 -c "import sys;print(round(max(0.0, float('${CU_BASE}') - float(sys.argv[1] or '${CU_BASE}')), 3))" "$(cu_balance || true)"; }

(cd "${SCRIPT_DIR}" && "${PYTHON:-python3}" r6_plan.py --check) || { echo "r6_plan.json 與目前的劇本／emotion_map 不一致，先執行 python3 r6_plan.py"; exit 2; }

session_up
echo "實際取得的卡型：${GPU_ACTUAL}"; echo "${GPU_ACTUAL}" > "${WORK}/meta/hardware.txt"
weights_cache_upload
echo "=== 環境準備 ==="
C upload -s "${SESSION_NAME}" "${R3_DIR}/setup_vm_r3.py" /content/setup_vm_r3.py
C exec -s "${SESSION_NAME}" --timeout 2400 --env "PACK_ASR_CACHE=${PACK_ASR_CACHE}" -f "${R3_DIR}/setup_vm_r3.py"
weights_cache_download
echo "CU 已用（環境準備後）：$(cu_used)"

echo "=== 上傳並於 VM 背景啟動 ==="
RESET_PY="$(mktemp)"
cat > "${RESET_PY}" <<'PYEOF'
import glob, os, shutil
os.makedirs("/content/anchors", exist_ok=True)
shutil.rmtree("/content/r6_out", ignore_errors=True)
os.makedirs("/content/r6_out/packs", exist_ok=True)
for p in ("/content/STOP",):
    if os.path.exists(p): os.remove(p)
print("reset ok")
PYEOF
C exec -s "${SESSION_NAME}" -f "${RESET_PY}"; rm -f "${RESET_PY}"
for f in "${R3_DIR}/r3_common.py" "${R3_DIR}/voices_r3.json" "${R3_DIR}/asr_equiv.json" "${SCRIPT_DIR}/produce_r6.py"; do
  C upload -s "${SESSION_NAME}" "${f}" "/content/$(basename "${f}")"
done
for f in "${SCRIPT_DIR}/../anchors/"*.mp3; do C upload -s "${SESSION_NAME}" "${f}" "/content/anchors/$(basename "${f}")"; done
C upload -s "${SESSION_NAME}" "${PLAN_SRC}" /content/r6_plan.json
vm_launch produce_r6.py /content/produce_r6.log "R6_MAX_MIN=${R6_MAX_MIN}"

POLL_PY="$(mktemp)"
cat > "${POLL_PY}" <<'PYEOF'
import json, os, subprocess, time
p = "/content/r6_out/progress.json"
d = json.load(open(p)) if os.path.exists(p) else {}
d["age_s"] = round(time.time() - d["updated"], 1) if d.get("updated") else None
d["alive"] = subprocess.run("pgrep -f '[p]ython3 produce_r6.py' >/dev/null", shell=True).returncode == 0
d["log_tail"] = subprocess.run("tail -n 2 /content/produce_r6.log", shell=True, capture_output=True, text=True).stdout.strip()[-300:]
print("PROGRESS_JSON " + json.dumps(d, ensure_ascii=False))
PYEOF
PARSE_PY="$(mktemp)"
cat > "${PARSE_PY}" <<'PYEOF'
import json, sys
done = set(open(sys.argv[1]).read().split())
line = next((l for l in sys.stdin.read().splitlines() if l.startswith("PROGRESS_JSON ")), None)
if not line:
    print("STATUS unknown"); sys.exit(0)
d = json.loads(line[len("PROGRESS_JSON "):])
state = "error" if d.get("error") else "finished" if d.get("finished") else "dead" if (not d.get("alive") and (d.get("age_s") or 0) > float(sys.argv[2]) * 60) else "running"
print(f"STATUS {state} | {d.get('phase')} 輪 {d.get('round')} 候選 {d.get('passed')}/{d.get('want')} take {d.get('takes')} 樣式 {d.get('style')} 距上次更新 {d.get('age_s')}s | {d.get('log_tail', '').splitlines()[-1] if d.get('log_tail') else ''}"[:260])
for p in d.get("packs", []):
    if p not in done: print(p)
PYEOF
RUN_ID="$(date +%Y%m%d-%H%M%S)"
PACK_DIR="${WORK}/packs/${RUN_ID}"; mkdir -p "${PACK_DIR}"
GOT="${WORK}/meta/got-${RUN_ID}.txt"; : > "${GOT}"

fetch_packs() {  # $1 = 輪詢輸出；下載尚未取得的 pack 並解壓到 raw/；印出 state
  local out="$1" status
  status="$(printf '%s\n' "${out}" | python3 "${PARSE_PY}" "${GOT}" "${STALE_MIN}")"
  echo "$(date +%H:%M:%S) $(printf '%s\n' "${status}" | head -n 1)" >&2
  printf '%s\n' "${status}" | tail -n +2 | while read -r pk; do
    [ -z "${pk}" ] && continue
    Ct 600 download -s "${SESSION_NAME}" "/content/r6_out/packs/${pk}" "${PACK_DIR}/${pk}" || continue
    tar -xf "${PACK_DIR}/${pk}" -C "${WORK}/raw" && echo "${pk}" >> "${GOT}"
    echo "  已下載並解壓 ${pk}" >&2
  done
  printf '%s\n' "${status}" | head -n 1 | awk '{print $2}'
}

echo "=== 輪詢並增量下載（每 ${POLL_S} 秒；CU 預算 ${CU_BUDGET}）==="
FINAL=""; STOP_SENT=0; last_cu=0
while true; do
  sleep "${POLL_S}"
  OUT_TXT="$(Ct 90 exec -s "${SESSION_NAME}" --timeout 60 -f "${POLL_PY}" 2>&1 || true)"
  state="$(fetch_packs "${OUT_TXT}")"
  now_s="$(date +%s)"
  if [ $((now_s - last_cu)) -ge 120 ]; then
    last_cu="${now_s}"
    used="$(cu_used)"; echo "  CU 已用 ${used}／${CU_BUDGET}"
    if python3 -c "import sys;sys.exit(0 if float('${used}') >= float('${CU_BUDGET}') - 0.12 else 1)"; then
      if [ "${STOP_SENT}" = 0 ]; then
        echo "!!! CU 已用 ${used}，接近預算 ${CU_BUDGET}：通知 VM 在這批結束後收尾"
        STOP_PY="$(mktemp)"; echo "open('/content/STOP','w').close(); print('STOP written')" > "${STOP_PY}"
        Ct 60 exec -s "${SESSION_NAME}" --timeout 30 -f "${STOP_PY}" >/dev/null 2>&1 || echo "STOP 寫入失敗（改由預算硬上限處理）"; rm -f "${STOP_PY}"
        STOP_SENT=1; STOP_AT="${now_s}"
      fi
    fi
    if python3 -c "import sys;sys.exit(0 if float('${used}') >= float('${CU_BUDGET}') else 1)"; then echo "!!! CU 已達預算：立刻收工"; FINAL=budget; break; fi
  fi
  if [ "${STOP_SENT}" = 1 ] && [ $((now_s - STOP_AT)) -ge 420 ]; then echo "!!! STOP 後 7 分鐘仍未結束：收工"; FINAL=budget; break; fi
  case "${state}" in
    finished) FINAL=ok; break ;;
    error|dead) FINAL="${state}"; break ;;
  esac
done

echo "=== 取回報告與 log ==="
OUT_TXT="$(Ct 90 exec -s "${SESSION_NAME}" --timeout 60 -f "${POLL_PY}" 2>&1 || true)"; fetch_packs "${OUT_TXT}" >/dev/null || true
for f in report progress; do Ct 300 download -s "${SESSION_NAME}" "/content/r6_out/${f}.json" "${WORK}/${f}${TAG}.json" || true; done
Ct 300 download -s "${SESSION_NAME}" /content/r6_out/takes.jsonl "${WORK}/takes${TAG}.jsonl" || true
Ct 300 download -s "${SESSION_NAME}" /content/produce_r6.log "${WORK}/produce_r6${TAG}.log" || true
Ct 300 download -s "${SESSION_NAME}" /content/setup_report.json "${WORK}/setup_report.json" || true
rm -f "${POLL_PY}" "${PARSE_PY}"

echo "=== 停止自己的 Colab VM ==="
C stop -s "${SESSION_NAME}"
trap - EXIT
colab sessions; colab usage
echo "CU 本次已用：$(cu_used)（預算 ${CU_BUDGET}；結束狀態 ${FINAL}）"

if [ "${SKIP_FINALIZE:-0}" != 1 ]; then
  echo "=== 本機：候選轉 mp3 ==="
  python3 "${SCRIPT_DIR}/finalize_r6.py" --work "${WORK}" --out "${OUT_BASE}/voice-r6" --hardware "$(cat "${WORK}/meta/hardware.txt" 2>/dev/null || true)" --cu-base "${CU_BASE}"
fi
[ "${FINAL}" = "ok" ]

#!/usr/bin/env bash
# 複製模式「參考句 A/B」driver（第 1.5 階段，預算 ≤ 0.8 CU）：打包 → 建 L4（取不到依序換 A100、T4）→ 環境準備（含 CAM++／ECAPA 試跑）→ VM 背景生成（ab_clone.py）→ 取回 tar → 停 VM → 本機分析＋A/B 試聽頁。
# 先決條件：第一階段試產的輸出在 <輸出根目錄>/voice-clone-pilot/work/clone_pilot（@cur 沿用其 c0／c2）。
#
# 用法：scripts/colab/voice/clone/run_ab_clone.sh [輸出根目錄=/tmp/seo-journey-audio]
# 環境變數：
#   CU_BUDGET          CU 預算（預設 0.8，以 `colab usage` 的餘額差計）。已用 ≥ 預算 − 0.15 就在 VM 放 STOP 檔（目前這批結束後收尾：舊成品嵌入、打包）；≥ 預算立刻收工並取回現有的東西
#   AB_MAX_MIN         VM 端生成階段上限分鐘（預設 12）
#   COLAB_GPU_FALLBACK 卡型順序（預設 L4,A100,T4；T4 自動用 fp16）
#   POLL_S             輪詢間隔秒數（預設 45）
#   PYTHON             本機 python（需要 numpy、soundfile）；預設 python3
#   DRY_RUN=1          只做本機打包與檢查（不開 VM、不花 CU），印出 bundle 內容後結束
#   RESUME=1           接手已經在跑的（自己的）session：跳過上傳、環境準備與啟動，直接輪詢；搭配 CU_BASE_OVERRIDE=<起算餘額>
#   SKIP_FINALIZE=1    只取回資料，不做本機分析與試聽頁
# 不需要 Hugging Face token：Qwen3-TTS-Base（Apache-2.0）、Paraformer、SenseVoice、WavLM、CAM++、ECAPA 皆公開。這支腳本不讀、不傳任何 token。
# 規則：只 stop 自己建立的 session（獨立 --config 檔）；結束一定 stop 並列出剩餘 session；腳本結束時沒有任何背景程序。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VOICE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
R3_DIR="${VOICE_DIR}/r3"
PRODUCE_DIR="${VOICE_DIR}/produce"
REPO="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
OUT_BASE="${1:-/tmp/seo-journey-audio}"
OUT="${OUT_BASE}/voice-clone-ab"
PILOT_WORK="${PILOT_WORK:-${OUT_BASE}/voice-clone-pilot/work/clone_pilot}"
WORK="${OUT}/work"
CU_BUDGET="${CU_BUDGET:-0.8}"
AB_MAX_MIN="${AB_MAX_MIN:-12}"
POLL_S="${POLL_S:-45}"
PY="${PYTHON:-python3}"
export COLAB_GPU_FALLBACK="${COLAB_GPU_FALLBACK:-L4,A100,T4}"
COLAB_CFG="${COLAB_CFG:-${OUT_BASE}/colab-voice-ab.json}"
SESSION_NAME="${SESSION_NAME:-voice-ab}"
mkdir -p "${WORK}/meta"

"${PY}" "${SCRIPT_DIR}/make_ab_plan.py" --check || { echo "ab_plan.json／ab_refs.json 與 make_ab_plan.py 不一致：先執行 python3 make_ab_plan.py"; exit 2; }
[ -f "${PILOT_WORK}/takes.jsonl" ] || { echo "找不到第一階段試產的輸出：${PILOT_WORK}"; exit 2; }
(cd "${REPO}" && node scripts/list-voice-lines.mjs --quiet) || true
LINES_JSON="${REPO}/scripts/audio/voice-lines.json"

# ---------------------------------------------------------------- 打包（程式、設定、參考音檔、舊成品 mp3 → 單一 bundle.tar，只上傳一次）
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
for f in "${R3_DIR}/r3_common.py" "${R3_DIR}/voices_r3.json" "${R3_DIR}/asr_equiv.json" "${PRODUCE_DIR}/emotion.py" "${PRODUCE_DIR}/emotion_map.json" "${PRODUCE_DIR}/speaker_map.json" "${PRODUCE_DIR}/produce.py" \
         "${SCRIPT_DIR}/clone_engine.py" "${SCRIPT_DIR}/spk_embed.py" "${SCRIPT_DIR}/breath.py" "${SCRIPT_DIR}/pilot_clone.py" "${SCRIPT_DIR}/ab_clone.py" "${SCRIPT_DIR}/setup_vm_clone.py" \
         "${SCRIPT_DIR}/refs.json" "${SCRIPT_DIR}/ab_refs.json" "${SCRIPT_DIR}/ab_plan.json" "${SCRIPT_DIR}/voices_clone.json"; do
  cp "${f}" "${STAGE}/"
done
cp "${LINES_JSON}" "${STAGE}/voice-lines.json"
mkdir -p "${STAGE}/refs" "${STAGE}/refs_ab" && cp "${SCRIPT_DIR}/refs/"*.flac "${STAGE}/refs/" && cp "${SCRIPT_DIR}/refs_ab/"*.flac "${STAGE}/refs_ab/"
tar -cf "${WORK}/bundle.tar" -C "${STAGE}" .
echo "bundle.tar：$(du -h "${WORK}/bundle.tar" | cut -f1)；現行錨點 $(ls "${STAGE}/refs" | wc -l | tr -d ' ') 個、A/B 參考版本 $(ls "${STAGE}/refs_ab" | wc -l | tr -d ' ') 個"
if [ "${DRY_RUN:-0}" = "1" ]; then tar -tf "${WORK}/bundle.tar" | sort; echo "DRY_RUN：不開 VM，結束"; exit 0; fi

# ---------------------------------------------------------------- Colab
# shellcheck source=../r3/colab_session.sh
source "${R3_DIR}/colab_session.sh"
trap 'session_cleanup; rm -rf "${STAGE}"' EXIT
cu_balance() { colab usage 2>/dev/null | sed -n 's/.*Current balance: \([0-9.]*\).*/\1/p' | head -n 1; }
CU_BASE="${CU_BASE_OVERRIDE:-$(cu_balance)}"; echo "CU 起始餘額：${CU_BASE}（預算 ${CU_BUDGET}）"
cu_used() { python3 -c "import sys;print(round(max(0.0, float('${CU_BASE}') - float(sys.argv[1] or '${CU_BASE}')), 3))" "$(cu_balance || true)"; }

session_up
echo "實際取得的卡型：${GPU_ACTUAL}"; echo "${GPU_ACTUAL}" > "${WORK}/meta/hardware.txt"
# CU 用量從「拿到 VM 的那一刻」起算：等 GPU 名額的時候（帳號同時只能一台，別人的 session 佔著）別人的 session 也在扣餘額，不能算在我頭上（第一次實測：等了 40 分鐘，起始餘額被別人的用量灌水成 1.21 CU）
if [ -z "${CU_BASE_OVERRIDE:-}" ]; then CU_BASE="$(cu_balance)"; echo "CU 起算餘額（取得 VM 後）：${CU_BASE}"; fi
echo "${CU_BASE}" > "${WORK}/meta/cu_base.txt"
if [ "${RESUME:-0}" != "1" ]; then
echo "=== 上傳並解開 bundle ==="
C upload -s "${SESSION_NAME}" "${WORK}/bundle.tar" /content/bundle.tar
UNPACK_PY="$(mktemp)"
cat > "${UNPACK_PY}" <<'PYEOF'
import os, shutil, tarfile
shutil.rmtree("/content/clone_ab", ignore_errors=True)
for p in ("/content/STOP", "/content/clone_ab.tar"):
    if os.path.exists(p): os.remove(p)
with tarfile.open("/content/bundle.tar") as t: t.extractall("/content")
print("bundle ok", len(os.listdir("/content")), "items;", len(os.listdir("/content/refs_ab")), "ab refs")
PYEOF
C exec -s "${SESSION_NAME}" -f "${UNPACK_PY}"; rm -f "${UNPACK_PY}"
echo "=== 環境準備（含 CAM++／ECAPA 試跑）==="
C exec -s "${SESSION_NAME}" --timeout 2400 -f "${SCRIPT_DIR}/setup_vm_clone.py" 2>&1 | tee "${WORK}/setup.out"
if ! grep -q '^SETUP_DONE' "${WORK}/setup.out"; then echo "環境準備沒有完成（見 ${WORK}/setup.out）：中止"; exit 3; fi
if ! grep -Eq '"extra_encoders": \["' "${WORK}/setup.out"; then
  echo "CAM++／ECAPA 都載入失敗，沒有比 WavLM 更強的說話人編碼器：中止（見 ${WORK}/setup.out）"; exit 4
fi
echo "CU 已用（環境準備後）：$(cu_used)"
vm_launch ab_clone.py /content/ab.log "AB_MAX_MIN=${AB_MAX_MIN}"
fi  # RESUME=1：driver 中斷後接手同一個（自己的）session，不重傳、不重跑環境準備、不重新啟動；CU_BASE_OVERRIDE 指定起算餘額

POLL_PY="$(mktemp)"
cat > "${POLL_PY}" <<'PYEOF'
import json, os, subprocess, time
p = "/content/clone_ab/progress.json"
d = json.load(open(p)) if os.path.exists(p) else {}
d["age_s"] = round(time.time() - d["updated"], 1) if d.get("updated") else None
d["alive"] = subprocess.run("pgrep -f '[p]ython3 ab_clone.py' >/dev/null", shell=True).returncode == 0
d["tar"] = os.path.exists("/content/clone_ab.tar")
d["log_tail"] = subprocess.run("tail -n 2 /content/ab.log", shell=True, capture_output=True, text=True).stdout.strip()[-260:]
print("PROGRESS_JSON " + json.dumps(d, ensure_ascii=False))
PYEOF
PARSE_PY="$(mktemp)"
cat > "${PARSE_PY}" <<'PYEOF'
import json, sys
line = next((l for l in sys.stdin.read().splitlines() if l.startswith("PROGRESS_JSON ")), None)
if not line:
    print("unknown | 沒有取得進度"); sys.exit(0)
d = json.loads(line[len("PROGRESS_JSON "):])
alive, age = d.get("alive"), d.get("age_s") or 0
state = "error" if d.get("error") else "finished" if (d.get("finished") and d.get("tar")) else "dead" if (not alive and age > 120) else "running"
print(f"{state} | {d.get('phase')} {d.get('takes')}/{d.get('total_takes')} take 輪 {d.get('round')} 距上次更新 {age}s tar={d.get('tar')} | {(d.get('log_tail') or '').splitlines()[-1] if d.get('log_tail') else ''}"[:240])
PYEOF

echo "=== 輪詢（每 ${POLL_S} 秒；CU 預算 ${CU_BUDGET}）==="
FINAL=""; STOP_SENT=0; last_cu=0; STOP_AT=0
while true; do
  sleep "${POLL_S}"
  OUT_TXT="$(Ct 90 exec -s "${SESSION_NAME}" --timeout 60 -f "${POLL_PY}" 2>&1 || true)"
  line="$(printf '%s\n' "${OUT_TXT}" | python3 "${PARSE_PY}")"; echo "$(date +%H:%M:%S) ${line}"
  state="${line%% |*}"
  now_s="$(date +%s)"
  if [ $((now_s - last_cu)) -ge 120 ]; then
    last_cu="${now_s}"; used="$(cu_used)"; echo "  CU 已用 ${used}／${CU_BUDGET}"
    if python3 -c "import sys;sys.exit(0 if float('${used}') >= float('${CU_BUDGET}') - 0.15 else 1)" && [ "${STOP_SENT}" = 0 ]; then
      echo "!!! CU 已用 ${used}，接近預算 ${CU_BUDGET}：通知 VM 目前這批結束後收尾"
      STOP_PY="$(mktemp)"; echo "open('/content/STOP','w').close(); print('STOP written')" > "${STOP_PY}"
      Ct 60 exec -s "${SESSION_NAME}" --timeout 30 -f "${STOP_PY}" >/dev/null 2>&1 || echo "STOP 寫入失敗（改由預算硬上限處理）"; rm -f "${STOP_PY}"
      STOP_SENT=1; STOP_AT="${now_s}"
    fi
    if python3 -c "import sys;sys.exit(0 if float('${used}') >= float('${CU_BUDGET}') else 1)"; then echo "!!! CU 已達預算：立刻收工"; FINAL=budget; break; fi
  fi
  if [ "${STOP_SENT}" = 1 ] && [ $((now_s - STOP_AT)) -ge 360 ]; then echo "!!! STOP 後 6 分鐘仍未結束：收工"; FINAL=budget; break; fi
  case "${state}" in
    finished) FINAL=ok; break ;;
    error|dead) FINAL="${state}"; break ;;
  esac
done

echo "=== 取回結果 ==="
PACK_PY="$(mktemp)"
cat > "${PACK_PY}" <<'PYEOF'
# 沒有 tar（預算收工或中途失敗）就把現有的輸出打包
import os, tarfile
if not os.path.exists("/content/clone_ab.tar") and os.path.isdir("/content/clone_ab"):
    with tarfile.open("/content/clone_ab.tar", "w") as t: t.add("/content/clone_ab", arcname="clone_ab")
print("tar", os.path.exists("/content/clone_ab.tar"))
PYEOF
Ct 120 exec -s "${SESSION_NAME}" --timeout 100 -f "${PACK_PY}" || true; rm -f "${PACK_PY}"
Ct 900 download -s "${SESSION_NAME}" /content/clone_ab.tar "${WORK}/clone_ab.tar" || echo "tar 下載失敗"
Ct 300 download -s "${SESSION_NAME}" /content/ab.log "${WORK}/ab.log" || true
Ct 300 download -s "${SESSION_NAME}" /content/setup_report.json "${WORK}/setup_report.json" || true
rm -f "${POLL_PY}" "${PARSE_PY}"

echo "=== 停止自己的 Colab VM ==="
C stop -s "${SESSION_NAME}"
trap 'rm -rf "${STAGE}"' EXIT
colab sessions; colab usage
CU_USED="$(cu_used)"; echo "${CU_USED}" > "${WORK}/meta/cu_used.txt"
echo "CU 本次已用：${CU_USED}（預算 ${CU_BUDGET}；結束狀態 ${FINAL}）"

if [ -f "${WORK}/clone_ab.tar" ]; then
  rm -rf "${WORK}/clone_ab"; tar -xf "${WORK}/clone_ab.tar" -C "${WORK}"
fi
if [ "${SKIP_FINALIZE:-0}" != 1 ] && [ -d "${WORK}/clone_ab" ]; then
  echo "=== 本機：A/B 分析與試聽頁 ==="
  "${PY}" "${SCRIPT_DIR}/analyze_ab.py" --pilot "${PILOT_WORK}" --ab "${WORK}/clone_ab" --out "${OUT}" --cu-used "${CU_USED}"
  "${PY}" "${SCRIPT_DIR}/build_page_ab.py" --pilot "${PILOT_WORK}" --ab "${WORK}/clone_ab" --out "${OUT}" --analysis "${OUT}/analysis_ab.json"
fi
[ "${FINAL}" = "ok" ]

---
name: seo-journey-director
description: seo-journey（《直到你找到我》）的導演工作手冊：如何配工（思考／驗收：Opus＋Neon；執行：Sonnet＋Hydrogen）、每 20 分鐘巡查回報、避免子代理空等、Colab 顯卡協調、驗收審查與退回、配音（先設計標準音色→再複製量產）與立繪表情修圖流程。在這個 repo 開始或接續任何委派工作、Colab 生成、角色語音或立繪素材製作時載入。
---

# seo-journey 導演工作手冊

適用：Opus 擔任導演與最終驗收，Neon 當驗收副手；實作交給 Sonnet，Hydrogen 當執行副手。回覆使用者一律繁體中文。
細節分冊：
- Colab 使用與顯卡協調 → [references/colab.md](references/colab.md)
- 角色語音（設計→複製量產）→ [references/voice.md](references/voice.md)
- 立繪表情修圖 → [references/art.md](references/art.md)

## 1. 配工

| 分組 | 角色 | 模型 | 負責 |
|---|---|---|---|
| 思考／驗收 | 主力：導演（我） | Opus | 拆任務、寫 brief、巡查、最終驗收、合併、commit/push、回報使用者 |
| 思考／驗收 | 副手 | Neon：`{providerInstanceId:"antigravity", model:"gemini-pro-orchestrator-neon"}` | 第二意見審查（交叉檢查程式與方案）、實際聆聽音檔、挑候選、看圖審查 |
| 執行 | 主力 | Sonnet：`{providerInstanceId:"claudeAgent", model:"claude-sonnet-5-5"}` | 程式、管線、腳本、測試、Colab 量產 |
| 執行 | 副手 | Hydrogen：`{providerInstanceId:"antigravity", model:"gemini-4-hydrogen"}` | 與 Sonnet 並行的獨立實作、SDXL 修圖等美術製作 |

- 寫的人不驗收自己的東西：執行組（Sonnet／Hydrogen）的產出由驗收組（Opus／Neon）審。
- Neon 與 Hydrogen 共用 Antigravity 額度（見 voice.md 第 6 點）。大量委派前先查額度；額度用完時，執行副手的工作改給 Sonnet，Neon 的聽審改由使用者聽。
- 小改動（幾行、單一檔案）我直接做，不走完整配工。

- 互相獨立的工作同時發出，例如語音給 Sonnet、立繪給 Hydrogen 並行；兩個執行者各用自己的 worktree，不改同一批檔案。但**兩邊都要 GPU 時，Colab 帳號同時只能一台**，見 colab.md。
- 會改 repo 的委派一律用 `isolation:"worktree"`。只讀的聽審委派用 `shared`，並在 brief 寫明「只寫報告、不改 repo、不開 Colab」。
- 每個 brief 都要能獨立看懂，因為子代理沒有對話歷史。brief 至少包含：
  1. 背景與使用者原話（抱怨了什麼）。
  2. 目標與驗收標準，要可量測（數字門檻、ΔE、通過率等）。
  3. 輸入素材的絕對路徑；基準檔要寫明是哪幾個。
  4. 分階段：先試產，**做完第一階段就停下回報**，等我下指令再量產，避免白花 CU。
  5. 預算：CU 上限。
  6. 硬性規則：秘密、Colab stop、不仿真人、不改 repo 名／package 名／localStorage 前綴 `seo-journey:`。
  7. 驗證指令（見 §5）。
  8. 回報格式：改了哪些檔、數據表、CU 花費、審查頁路徑、已知風險。最後一律用繁體中文回報。
  9. 「commit 到你的分支，不要 push、不要 merge」。

## 2. 回報與巡查（避免子代理空等）

- 有委派在跑時，用 CronCreate 開每 20 分鐘的巡查（`*/20 * * * *`，任務 prompt 寫清楚要查什麼）。每次巡查：
  1. 用 `t3_thread_read`（view `activity`、limit 約 8）看子代理最新動作，不要只看狀態。
  2. 用 `colab sessions`、`colab usage` 看 GPU 與 CU。
  3. 卡住或偏離方向就用 `t3_thread_send`（mode `steer`）修正。
  4. 用繁中向使用者簡短回報。
- 沒有委派在跑時就用 CronDelete 停掉巡查，並告訴使用者。
- 使用者會抱怨「很久沒回報」：長操作前先用 `send_to_user` 說一句在做什麼。
- **子代理的「排程重試」不可信**：任務一旦標成 completed，它說的「3 分鐘後自動重試」不會發生。對策是在 brief 或退回訊息中要求：
  - 等待外部資源（例如 GPU 被占）時，在前景用有上限的迴圈輪詢，例如每 60 秒查一次、最多 60 分鐘。
  - 超過上限就停下，回報目前成果，不要硬開，也不要說「之後再試」就結束。
- 長任務由子代理把 Colab driver 放背景跑並寫 log，自己在前景用有上限的迴圈 `grep` log（每 10 秒一次、最多約 10 分鐘），反覆直到完成。
- 子代理完成時會喚醒我，我不需要輪詢 `task_status`。

## 3. 審查模式

- **審查頁一律做成單一 HTML，音檔、圖片全以 base64 內嵌**。使用者的檢視器打不開相對路徑，聽不到、看不到；這是硬性要求。
- **音檔**：我聽不到，所以由 Neon 實際聆聽。
  - 報告寫到 `gemini_review.md`，挑選結果存成 `picks.json`（`{"scene/key":"c1"}`）。
  - 數字只當輔助：CER 0 也可能念錯，例如「做 FAQ」被念成「作為 F一Q」時 CER 仍是 0。
- **圖片**：我自己看。
  - 用 PIL 把基準圖和新圖的臉部裁切放大 2 倍並排（venv 見 §5），逐張比對瞳色、眼型、線條、對稱、雜訊。
  - 要求子代理附上客觀數據，例如虹膜 LAB ΔE（< 8）、外框 0px 偏移、Alpha 0 差異。
- **驗收沒過就退回**：用 `t3_thread_send` 送回同一個子代理（保留 context、同一個 worktree），寫具體問題與建議修法，並追加預算上限。反覆到通過。
- 主觀素材（音色、表情）在我驗收後，再給使用者審查頁做最後確認。

## 4. 驗收後收尾（同一輪內做完）

1. 在 main 上執行 `git merge --no-ff <branch>`。
2. 跑 §5 的檢查。
3. 確認子代理有在 `task.md` 補紀錄；沒有就由我補，一條、繁中、含數據與 CU。
4. commit（尾端加 Co-Authored-By）並 push。
5. `git worktree remove <path>`，再 `git branch -d <branch>`。子代理還在用的 worktree 不刪。

## 5. 檢查指令

- `npm run typecheck`
- `npx vitest run`：301+ 項。
- `npm run build`：首包 `index-*.js` gzip 必須 < 250KB，目前約 208KB。
- `npm run e2e`：完整通關。
- `node e2e/voice.mjs --preview`：語音 e2e。
- `npm run art:check`：71/71。
- Python 測試：`scripts/colab/voice/{r3,produce,clone}/tests_*.py`，系統 Python 缺套件（PIL 架構也不符），在 scratchpad 建 venv：`python3 -m venv <scratchpad>/venv && <scratchpad>/venv/bin/pip install numpy pypinyin opencc-python-reimplemented soundfile pillow`。
- `bash scripts/colab/voice/r3/tests_colab_session.sh`

## 6. 硬性規則

- Hugging Face token 存在本機秘密檔，路徑記在導演的本機記憶 `hf-token-handling`，不寫進 repo：
  - 絕不 print、echo、cat，不寫進任務文字、腳本、log、commit、命令列參數或 `--env`。
  - 只能 `colab upload` 暫放到 VM 的 `/content/.hf_token`，下載完立刻刪除。
  - 模型是公開的就完全不用。
- 只用文字描述設計聲音；聲音複製只能複製本專案自己設計出的合成錨點，絕不用真人錄音；提示詞不提真人或作品名。
- 授權標示：
  - 角色語音：「角色語音：Qwen3-TTS 生成（Apache-2.0）」，放在標題畫面、設定、音樂鑑賞、README。
  - 背景音樂：ACE-Step 1.5（MIT）。
  - 用到 Stable Audio Open 時要標「Powered by Stability AI」。
- 不改 repo 名、package 名、localStorage 前綴 `seo-journey:`。
- 不留背景程式；Colab session 用完一定 stop。

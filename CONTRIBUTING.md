# CONTRIBUTING（平行開發約定）

規格見 `plan.md`，任務進度見 `task.md`。指令：`npm run dev | build | preview | typecheck | test`。路徑別名 `@/` = `src/`。

## 目錄所有權（各階段只改自己的目錄，避免衝突）
| 階段 | 專屬目錄 |
|---|---|
| P1 美術 | `src/art/**`、`public/art/**`、`src/index.css`（主題 token）、`src/ui/TitleScreen.tsx` 的視覺 |
| P2 系統 | `src/systems/**`、`src/ui/schedule/**` 等新 UI、`src/content/activities.ts`、`src/store/game.ts`（只加欄位/動作） |
| P3 劇本 | `src/content/scenes/**`、`src/content/knowledge.ts`（只填 `BODY`） |
| P4 小遊戲 | `src/minigames/**`、`src/content/minigames/**`（資料）、圖鑑/相簿 UI |
| 共用型別 | `src/engine/types.ts`（改動需通知所有階段） |

## 穩定介面（不要改簽名）
- `src/art/characters/index.tsx`：`<CharacterSprite id face speaking />`（600×1000 viewBox，高度撐滿父層）
- `src/art/backgrounds/index.tsx`：`<Background id time />`（填滿 1280×720 父層）
- 圖片覆蓋：以 WebP 為準（`public/art/<id>/<face>.webp`、`public/art/bg/<id>.webp`、`public/art/cg/<id>.webp`），由 `scripts/process-art.mjs` 處理並寫入 `public/art/manifest.json`（鍵 `"<id>/<face>"`、`"bg/<bgId>"`、`"cg/<cgId>"`，值為路徑字串）。製作規格與流程見 `docs/art-requests.md`；`npm run art:check` 檢查進度。
- 圖片載入（避免「先閃 SVG 再換 WebP」）：`src/main.tsx` 先等 manifest ＋標題畫面圖（上限 6 秒，期間顯示 `index.html` 內的啟動畫面）；`startScene` 會先預載整個場景用到的 bg／立繪／CG（上限 4 秒，超過 200ms 顯示「讀取中…」覆蓋層）；非劇本畫面用 `<ArtGate>`。manifest 尚未載入完成或圖片尚在下載時，美術元件只畫透明／深色底，**不畫 SVG**；SVG 只在 manifest 確定沒有該條目或 `<img>` 載入失敗時才用。新增非劇本畫面或新的圖片用途時，把用到的圖加進 `src/art/specs.ts`。改動後用 `npm run check:flash`（Fast 3G 節流）驗證從未渲染 SVG。
- `src/minigames/index.tsx`：`<MinigameHost id onResolve(won) />`
- `src/audio/index.ts`：`audio.sfx(id)`、`audio.bgm(id)`、`audio.stopBgm()`、`audio.currentBgm`（簽名不變，見下方「音訊」）；角色語音另有 `audioVoice`（見「音訊 → 角色語音」）

## 系統列（右上角）
遊戲中所有畫面（劇本、排程、公佈欄、週末、週報、結局、小遊戲）的「狀態／圖鑑／選單 (Esc)」都由 `src/ui/SystemBar.tsx` 統一渲染（掛在 `VNStage`，舞台座標右上角）；劇本畫面另有「自動／快轉／紀錄／隱藏」，小遊戲只顯示「選單」。**各畫面不要再自己放系統按鈕**；非劇本畫面的內容面板上緣保留 56px（`pt-14`）給系統列。Esc 快捷鍵由 `useVNInput`（在 `VNStage` 掛載）處理，所有遊戲中畫面都有效。e2e 的 `assertSystemBar` 會檢查每個畫面只有一條系統列、內容區沒有殘留系統按鈕。

## 劇本寫法
- 一個檔案一個場景：`export default scene('<id>', [...])`，**檔名（不含 .ts）必須等於 scene id**，且全專案不可重名。
- 檔案放 `main/ dates/ side/ endings/`，會被 `import.meta.glob` 自動註冊——**不要手動編輯 `src/content/scenes/index.ts`**。
- 每行對白 ≤ 45 字、不得空白；`{name}` 為玩家名字。角色／表情／背景／知識卡／小遊戲 ID 都是型別，拼錯會編譯失敗。
- 新增知識卡 ID：`src/content/knowledge.ts`；新增小遊戲 ID：`src/content/minigames/index.ts`；新增背景：`src/content/backgrounds.ts`。
- `npm test` 內含 `tests/scriptLint.test.ts` 與 `src/systems/estimate.ts` 時長估算。

## 狀態與存檔
- 遊戲狀態：`useGame`（`src/store/game.ts`）；設定：`useSettings`（欄位與舊設定遷移見「音訊」）；跨存檔資料（圖鑑/結局/CG/已讀）：`useGlobal`；UI 狀態：`useUI`。
- 要存進存檔的欄位加在 `PersistedGame`（`src/store/save.ts`），**並**：升 `SAVE_VERSION`、新增 `migrations[n]`、補 `normalizeData` 預設值、補測試。
- 所有 localStorage 存取只能透過 `src/store/storage.ts`。

## 系統 ↔ 劇本 介面約定（P2 與 P3 共同遵守）
**場景 ID（＝檔名）**
- 主線 `main/`：`prologue`、`w1`～`w6`、`festival`
- 結局 `endings/`：`end-blackhat`、`end-true`、`end-rin`、`end-hare`、`end-mirai`、`end-normal`、`end-bad`
- 約會 `dates/`：`date-rin-1`～`3`、`date-rin-casual`（hare、mirai 同理）、`weekend-rest`（在家休息）
- 支線 `side/`：`sq-r1`～`sq-r3`、`sq-h1`～`sq-h3`、`sq-m1`～`sq-m3`、`sq-x1`

**流程分工**
- P2 依每週流程呼叫上述場景；`festival` 結束後由 P2 依 plan §2.6 判定並播放 `end-*`。
- 第 6 週的人工處罰（`blackhat ≥ 1`）**寫在 `w6` 劇本內**（`when(flag('blackhat','gte',1), …)`），P2 不重複扣分。
- 週末約會：P2 決定播放哪一場（依該角色已約會次數旗標 `dateCount.rin` 等，以及第 3 場的好感度 ≥ 55 門檻），並在播放後遞增次數旗標；劇本不需處理次數。
- 支線完成：P2 在支線場景結束後設 `sq.<id>.done = true`；解鎖規則由 P2 負責（plan §3.5）。

**旗標命名**
- `blackhat`（數字）、`kuroPending`（第 4 週選「讓我考慮」）、`w6Choice`（數字：1＝rin、2＝hare、3＝mirai）

**資料檔**
- 評語、排程小插曲、失誤台詞、保健室、公佈欄文案：`src/content/flavor.ts`（形狀已固定；P3 填內容，P2 讀取）
- 活動 ID：`src/content/activityIds.ts`；活動數值：`src/content/activities.ts`（P2）
- CG ID：`src/content/cgs.ts`（P1 繪製 `src/art/cg/`，P3 以 `cg(id)` 呼叫）
- 背景另有 `home`（主角房間）、`infirmary`（保健室）

## 平衡（改任何好感／能力數字、門檻、權重前必讀）
- `tests/fullSim.ts` 會用**真實劇本**＋真實排程／支線／約會／結局邏輯，搭配多種「玩家行為」策略（偷懶點擊、隨機亂玩、用心均衡、偏愛某角色、專攻、被黑川誘惑、擺爛…）模擬通關。
- `tests/balance.test.ts` 是回歸測試：用心玩可拿真結局但按鈕狂點不行、專情於一人必走她的結局、7 個結局都能達成。改數值後跑 `npm test`；想看完整分布表：`BALANCE_REPORT=1 npx vitest run tests/balance.test.ts`。
- 全域旋鈕在 `src/systems/score.ts` 的 `TUNING`（`statScale`、`bondMax`）；推薦排程在 `src/content/activities.ts` 的 `RECOMMENDED_SCHEDULE`。
- 黑帽結局需要 `blackhat ≥ 2`：第 4 週接受＋第 6 週再接受（第 6 週的再次邀約在 `kuroPending` 或 `blackhat ≥ 1` 時出現）。
- 個人結局情感門檻：分數最高者達 ≥ 60 之外，還必須看過她的第 3 場約會（`dateCount.<h> ≥ 3`）或第 6 週雨夜選了她（`w6Choice`：1=rin、2=hare、3=mirai）；只看分數最高者，未達門檻則落回普通／壞結局，避免無感情選擇的偷懶點擊誤入告白結局。
- 體力／壓力經濟另有 `tests/economy.test.ts`（`tests/economySim.ts`）：最佳可持續節奏是「3 格工作＋1 格休息」，4 格硬撐會因為焦躁（壓力 ≥ 60，工作收益 ×0.75）、失誤（壓力 ≥ 80，30%）、倒下（體力歸 0 會失去當週週末約會）而吃虧。改活動的體力／壓力數字前先看它。
- 好感度與能力的顯示：網站儀表板的指標由 `src/systems/siteMetrics.ts` 從五項能力推導（示意數據，非真實預測）；結局的「實戰檢查清單」文字在 `src/content/checklist.ts`（38 張知識卡各一條，新增知識卡時要同步補）。
- 劇本裡可用 `hasCard('<id>')` 判斷是否學過知識卡，或用 `seen('<sceneId>')` 判斷是否完成特定場景（例如搜尋祭簡報的進階選項依 `seen('sq-r3')`／`seen('sq-h3')`／`seen('sq-m3')` 出現）。
- 小遊戲星等：3 顆＝第一次全對／零失誤／搜尋結果分數 ≥ 90；2 顆＝第一次過關；1 顆＝重試後過關。最高星等存在 `useGlobal.stars`。

## 音訊
`src/audio/` 是播放引擎：`manifest.ts`（解析／dB 換算／備援選擇）、`engine.ts`（可注入後端的狀態機，單元測試見 `tests/audio.test.ts`）、`webBackend.ts`（Web Audio：載入解碼、無縫循環、交叉淡化）、`synth.ts`（合成聲備援）。呼叫點只用 `audio.sfx(id)`／`audio.bgm(id)`／`audio.stopBgm()`／`audio.currentBgm`。

**音檔契約**
- 檔案：`public/audio/bgm/<id>_c<N>.mp3`（每首 3 版）、`public/audio/sfx/<id>_c<N>.mp3`（每種 4 版）。**只放成品 MP3**（不放頻譜 PNG、接縫片段、原始 WAV）。
- `public/audio/manifest.json`：鍵為 `bgm/<id>` 或 `sfx/<id>`；沒有的條目就是沒有音檔（走合成聲）。**這份檔案由腳本產生，不要手抄**（見下）。每個 id 可列多個版本與預設版本：
  ```json
  {
    "bgm/title": {
      "default": "c2",
      "variants": {
        "c1": { "src": "/audio/bgm/title_c1.mp3", "loopStart": 14.013, "loopEnd": 114.474, "duration": 114.474 },
        "c2": { "src": "/audio/bgm/title_c2.mp3", "loopStart": 20.027, "loopEnd": 110.713, "duration": 110.713 }
      }
    },
    "sfx/click": {
      "default": "c1",
      "variants": { "c1": { "src": "/audio/sfx/click_c1.mp3" }, "c3": { "src": "/audio/sfx/click_c3.mp3", "synth": true } }
    }
  }
  ```
  - 版本欄位：`src` 必填；`loopStart`／`loopEnd`（秒，僅 BGM）省略時整首循環，兩者都給但 `loopEnd <= loopStart` 視為無效並整首循環；`gainDb` 省略＝0，限制在 −60～+12 dB；`duration`（秒，選填）只供鑑賞畫面在下載前顯示總長；`synth: true` 表示程式合成（非 AI 生成），鑑賞畫面標註「合成」。版本 id 為英數、`_`、`-`（慣例 `c1`…`c4`，畫面顯示為版本 A…D）。壞掉的版本會被忽略，一個 id 沒有任何有效版本就整個忽略。
  - `default`：玩家沒選過時用的版本（不存在時用第一個版本）。
  - **舊的單一版本寫法仍可讀**：`{ "src": "...", "loopStart": 8.2, "loopEnd": 104.6, "gainDb": 0 }`，視為只有一個版本 `default`。
- **產生 manifest**：`node scripts/build-audio-manifest.mjs`。資料來自 `scripts/audio/bgm-candidates.json`、`scripts/audio/sfx-candidates.json`（產製流程輸出的 `candidates.json`，含 loop 點與資料建議的首選），並檢查 `public/audio/` 的 MP3 都在、沒有多餘檔案；`--check` 只比對不寫檔。重產音檔後把新的 `candidates.json` 複製到 `scripts/audio/` 再執行。`tests/audioAssets.test.ts` 會檢查 manifest 與檔案一致。
- **玩家選版本**：`useSettings.audioVariants`（`bgm/<id>`／`sfx/<id>` → 版本 id，經 `storage.ts` 持久化，「恢復預設」會清掉）。引擎每次播放都依它挑版本（`resolveVariant`：設定值 → manifest `default` → 第一個）；設定改變時（`audio/index.ts` 訂閱）預載新採用的音效，若該首 BGM 正在播就交叉淡化到新版本。SFX 只預載「採用中的那一版」，其他版本到鑑賞畫面試聽時才下載。
- **音樂鑑賞畫面**：標題主選單「音樂鑑賞」（`overlay: 'music'`，`src/ui/MusicGallery.tsx`，在 `App.tsx` 以 `lazy` 載入，不增加首包）。曲名與用途、音效中文名寫在該檔案頂端的常數。試聽走引擎的預覽 API（`audioPreview`：`begin／end／playBgm／pause／stop／playSfx`，狀態用 `subscribe／getState` 給 `useSyncExternalStore`）：進入時遊戲 BGM（標題曲）淡出、離開時依採用的版本恢復；試聽同樣走 `loopStart`／`loopEnd` 無縫循環，**一次只播一首**，點播放才下載（載入中顯示轉圈），BGM 解碼緩衝最多保留 5 首（每首約 40MB）。新增 BGM／SFX id 時，記得同步更新該檔的名稱常數。
- **授權標示**：背景音樂 ACE-Step（Apache 2.0）、音效 Stable Audio Open（Stability AI Community License，須標示「Powered by Stability AI」）、角色語音 Qwen3-TTS（Apache-2.0，標示「角色語音：Qwen3-TTS 生成（Apache-2.0）」）。鑑賞畫面底部、標題畫面左下角、設定面板底部都有標示，不要移除。
- **BGM 狀態與銜接**：劇本的 `bgm(id)` 指令會同時記進舞台狀態 `stage.bgm`（隨存檔保存）；讀檔不會重播指令，所以 `loadPersisted` 會依 `resumeBgm()`（`src/store/save.ts`：存檔記錄 → 否則依週次／階段預設 `daily`／`festival`／`warm`）呼叫 `audio.bgm()`。`TitleScreen` 掛載時播 `title`、卸載時**不**淡出，由下一次 `audio.bgm()` 交叉淡化接手（新遊戲的序章 `bgm`、讀檔的恢復曲），所以標題曲會一直播到下一首被要求為止。非劇本畫面（排程、公佈欄、週末、週報）沿用上一個劇本的 BGM。
- BGM id：`title`（標題畫面）、`daily`、`warm`、`festival`、`tense`；SFX id：`click blip choice card grow bond fail win`。新增 id 時同步更新 `src/audio/synth.ts` 的型別與合成備援。

**備援規則**：manifest 沒有該 id、manifest 載入失敗、採用的版本音檔下載或解碼失敗（含尚未下載完成的 SFX），一律沿用 `src/audio/synth.ts` 的合成聲，行為與沒有音檔時完全相同。

**播放行為**：瀏覽器在使用者互動前不允許出聲，第一次互動（點擊／按鍵）才建立並 resume AudioContext，之後補播目前應播的 BGM 並預載所有 `sfx/*`；BGM 按需下載、解碼後快取，切曲約 1 秒等功率交叉淡化（新曲還在下載時舊曲繼續播），同一首重複呼叫不重啟，`stopBgm()` 淡出；SFX 同一個 id 最多同時 4 個聲部，`blip` 保留 65ms 節流。音量＝固定基準值（BGM 匯流排 0.3、音效 0.6，見 `engine.ts` 的 `BGM_VOLUME`／`SFX_VOLUME`）× 檔案基準 0.8 × `gainDb`；建議音檔先正規化（峰值約 −1 dBFS），再用 `gainDb` 微調。

**音樂／音效／語音開關**（設定面板，`src/ui/Switch.tsx`：`role="switch"`＋`aria-checked`、ON／OFF 文字、Tab 聚焦 Space／Enter 切換）
- 設定存布林值 `musicOn`／`sfxOn`／`voiceOn`（預設全開，經 `storage.ts` 持久化，`恢復預設`全開），**不再有音量滑桿**。舊設定的 `bgmVolume`／`sfxVolume`（數值）在讀取時遷移（`normalizeSettings`）：> 0 → 開、0 → 關；下次儲存時舊欄位就消失。新增設定欄位請一併補進 `normalizeSettings` 與 `tests/settings.test.ts`。
- 關閉音樂：目前的 BGM 淡出（約 1 秒），`bgm(id)` 只記下「應播」的曲目、不載入也不播放；重新打開時恢復應播的那首。音樂鑑賞畫面在音樂（或音效）關閉時顯示「音樂已關閉／音效已關閉」並提供就地開啟的按鈕（關閉時試聽是靜音的）。關閉音效：`audio.sfx()` 直接略過。
- 引擎吃設定的入口是 `AudioEngine.settingsChanged()`（`audio/index.ts` 訂閱 store 後呼叫）。

**角色語音**（`voicePlayer.ts`、`voiceKey.ts`、`voiceManifest.ts`、`voiceText.ts`；UI 端 `src/ui/useVoice.ts`、`autoAdvance.ts`）
- **誰有語音**：凜 `rin`、晴 `hare`、未來 `mirai`、索老師 `sensei`、黑川 `kuro`，以及無立繪 NPC（`npc(name, text)`）。**主角 `me` 與旁白 `narr` 沒有語音。**
- **檔案契約**：`public/audio/voice/<sceneId>/<key>.mp3`，`public/audio/voice/manifest.json` 以 `"<sceneId>/<key>": { "src": "/audio/voice/<sceneId>/<key>.mp3", "duration": 秒 }` 對應（`duration` 選填；目前沒有音檔時整份是 `{}`）。manifest 沒有條目＝這行沒有語音，行為與沒有語音機制時完全相同；下載失敗、逾時（4 秒）一樣退回無語音。`tests/voiceAssets.test.ts` 檢查 manifest 與檔案一致。**只放成品 MP3。**
- **key 規則**（`voiceKey(who, text, npcName?)`）：`SHA-1("<說話者 id>\n<台詞原文>")` 的前 12 碼（小寫十六進位）。台詞原文是劇本裡的字串，**保留 `{name}` 佔位符、不代入玩家名字**；NPC 的說話者部分是 `npc:<名牌>`（不同 NPC 說同一句可以配不同聲音）。因為只看「說話者＋原文」，調整台詞順序、在場景別處插入台詞，語音都還對得上；台詞文字（含標點）一改，key 就變、舊語音自然失效（退回無語音，重新產生即可）。runner 在每個有語音的 `say` Pause 上帶 `voice`（key），對話紀錄存檔也記它（`BacklogEntry.voice`，舊存檔沒有也能讀）。
- **產生流程**：`node scripts/list-voice-lines.mjs` 列出所有需要配音的台詞，寫入 `scripts/audio/voice-lines.json`（決定性輸出，劇本改了就重跑並一起提交）。每筆有 `sceneId`、`key`、`speaker`（NPC 另有 `name`）、`face`、`text`（原文）、`voiceText`（**配音用文字**）、`hasName`、`lineIds`（同場景同說話者同原文的行共用一個 key／一個音檔）；`nameInline: true` 表示 `{name}` 夾在句中（例如「和{name}在天台」），去掉後不通順，請劇本作者改寫；配音用文字為空的行放在 `skipped`、不配音；`stats` 有各說話者的行數統計。
- **配音用文字規則**（`voiceText(text)`，有單元測試 `tests/voiceText.test.ts`）：① 去掉 `{name}`（主角名字可自訂，語音唸不出來）並收乾淨多出的標點——「{name}，謝謝你」→「謝謝你」、「謝謝你，{name}。」→「謝謝你。」、「結論先說：{name}，我喜歡你」→「結論先說：我喜歡你」；名字兩側都有標點時留下較強的那個（句末 > 逗號類）；② 去掉括號內的舞台指示：「（小聲）謝謝你」→「謝謝你」（全形／半形括號、可巢狀）；③ 處理後為空字串或只剩標點（例如「{name}！」「……」「（嘆氣）」）→ 回傳 `null`，該行不配音。其餘文字（含開頭的「……」、「！」）原樣保留。
- **播放行為**：顯示有語音的一行時播放（`useVoicePlayback`，掛在 `useVNInput`）；推進（`useGame.advance` 同步停止）、跳過、選項出現、開任何覆蓋畫面（選單／紀錄／存讀檔／設定…）、快轉（Ctrl）、關閉語音、離開遊戲回標題時停止（約 0.12 秒淡出）；快轉期間不播。自動播放模式等語音播完（`autoAdvanceDelay`：語音載入／播放中不計時）再加上原本的自動間隔才前進，沒有語音的行照原本邏輯。播放語音時 BGM 自動壓低 −6 dB（匯流排後的 ducking 節點，0.15 秒壓低、0.5 秒回復），連續兩行有語音時保持壓低不會忽大忽小。**語音關閉時完全不載入**（連 manifest 都不抓）；語音檔按需載入，並預載接下來 3 行（只看不分歧的範圍：遇到選項或 `when` 就停），解碼緩衝最多 24 筆（LRU）。對話紀錄（Backlog）中有語音的行旁邊有重播按鈕（再按一次停止；語音關閉時不顯示）。
- 呼叫點只用 `audioVoice.play／stop／prefetch／manifest／getState／subscribe`（`src/audio/index.ts`）。

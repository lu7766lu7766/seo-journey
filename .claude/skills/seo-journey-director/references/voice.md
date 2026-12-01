# 角色語音：先設計標準音色，再用複製量產

完整歷程與數據在 `docs/voice-casting.md`（§1–§15）。這裡記的是標準流程與學到的教訓。

## 核心原則

**用文字描述（VoiceDesign）逐句生成，會讓同一角色每句都是不同的人。**

- 舊成品 798 句用說話人辨識（CAM++）檢查：只有 51% 被判成正確角色，凜只有 31%，NPC 少女 7%。
- 改成複製量產後是 99.5%。
- 同角色兩兩相似度的中位數從 0.45–0.71 提升到 0.64–0.87。

所以流程固定為兩段：

### 第一段：選角（設計標準音色）

1. 模型用 `Qwen3-TTS-12Hz-1.7B-VoiceDesign`（Apache-2.0），只寫正向的聲音描述，不寫否定句、不提真人。
2. 每個聲音產生多個 take，經過守門（見下方）後做成單檔 base64 試聽頁。
3. 先由 Neon 聽審，最後**由使用者挑選錨點**。使用者沒選的角色由導演決定。
4. 錨點放在 `scripts/colab/voice/anchors/`（mp3 與 `anchors.json` 的 `anchor_source`）。原始 24 kHz WAV 轉成 FLAC，存放在 `scripts/colab/voice/clone/refs/`，逐字稿在 `refs.json`。逐字稿必須和音檔完全一致，並用 ASR 核對（拼音 CER 0）。

目前錨點：

| 聲音 | 角色 | 原始 take |
|---|---|---|
| hare_D | 晴 | r3 `hare_D__hare_2__r0t0` |
| kuro_A | 翔 | r3 `kuro_A__kuro_3__r0t1`，107 Hz 低沉 |
| mirai_A | 未來 | r2 `mirai_A__A__mirai_4__r0t0` |
| rin_A | 凜 | r2 `rin_A__A__rin_1__r0t0` |
| sensei_A | 千尋老師 | r2 `sensei_A__A__sensei_3__r0t0` |
| npc_woman_A | 成年女性 NPC | r3 `npc_woman_A__npc_woman_3__r0t2` |
| npc_girl_A | NPC 少女 | r2 `npc_girl_A__A__npc_girl_1__r0t0` |
| npc_boy_A | NPC 少年 | r2 `npc_boy_A__A__npc_boy_1__r0t0`，只有 2.8 秒，短句較不穩 |

角色與聲音的對應在 `scripts/colab/voice/produce/speaker_map.json`。

### 第二段：量產（聲音複製）

1. 模型改用 `Qwen3-TTS-12Hz-1.7B-Base`（Apache-2.0，公開、不需 token），用錨點錄音加逐字稿做 ICL 複製。每個聲音只建一次 clone prompt，所有台詞共用。
   - 程式在 `scripts/colab/voice/clone/`，`produce.py` 用 `PRODUCE_ENGINE=clone` 啟用。
2. 複製模式**沒有情緒指令**，情緒只能靠台詞與標點。優先順序是「音色一致」優先於情緒起伏。取樣溫度 0.7 與 0.9 差別不大。
3. 一律先試產：每個聲音挑 8–10 句跨情緒的台詞，包含極短句、縮寫句、「哎呀」開頭、句首 SEO，各生成 3 個候選。
   - 試產頁要把舊版和新版並排，並附一致性數據。
   - 交 Neon 聽審後，才全量量產。
4. 換引擎後，舊引擎鎖定的版本（pins）就是舊音色，要封存，改用新管線重做。
5. **錨點的情緒和氣息會傳到每一句**（Gemini 實聽 316 段後的結論）：
   - 晴的錨點是 318 Hz 的亢奮句，結果低落句聽起來像在炫耀。
   - 未來的錨點帶恐懼氣音，結果開心句聽起來像要哭。
   - 翔的錨點是 107 Hz 的陰鬱句，結果推銷句和驚慌句都被壓平。
   - 錨點裡的換氣，被複製成大約 1/3 到 1/2 候選句首的大吸氣。

   所以複製用的參考句要另外挑：
   - 情緒中性、4–7 秒、句子完整、沒有喘氣或嘆氣。理想範例是千尋那段 7.44 秒的錨點。
   - 只能從同一聲音設定的既有 take 裡換，換了要讓使用者用 A/B 試聽確認。
   - 參考句的頭尾要裁掉吸氣。量產的後處理要偵測句首吸氣，能裁就裁，裁不乾淨就改選其他候選。
6. Antigravity（Neon／Hydrogen 共用）有使用額度上限（曾用完，要等約 101 小時才恢復）。大量聽審前先估算段數。額度用完時改由使用者聽，審查頁要附上白話的比較重點。

## 文字前處理（`prep_text`，任何引擎都要用）

- OpenCC 繁轉簡（避免粵語腔），並做以下替換：
  - 妳→你、姊→姐（避免「學姊」念成「學子」）、牠→它、祂→他。
  - 「……」改成「，」。
  - 句首「哎呀」改送「哎呀！」，避免變成長嘆氣。
- 縮寫逐字母、以頓號分隔：SEO、AEO、GEO、LCP、INP、CLS、FAQ、www。
  - **句首的 SEO 改送「S-E-O」**，否則一律被念成「四歐」。
- 一般英文單字照英語發音。
- 移除句首孤立的標點；「！！」改成「！」；檔名或網域裡的「.」念「點」。

## 守門（自動）

- **CER**：無聲調拼音 CER，片段依序對齊，英文詞算一格。
  - 句尾「啦」允許聽成「了」。
  - 「著」接受 zhe、zhuo、zhu、zhao。
  - 有英文的句子會標 `english_warn`。
- **語種**：SenseVoice 判為 zh；量產要補回 Whisper 的粵語偵測。
- **句首縮寫**：開頭被辨識成「四歐」「ICU」之類就擋下。
- **F0 範圍**：依聲音設定，複製後要依新的分佈重訂。晴與未來的參考句偏高，舊上限會誤擋。
- **說話人相似度**：WavLM 太弱，改用 CAM++（Apache-2.0）為主。
- 1 個字以內的極短句跳過守門，靠耳朵確認。
- 起音延遲（pyin）只記錄，不擋，因為實測全是誤判。
- **響度**：−17.3～−16.5 LUFS，true peak ≤ −2 dBTP，短句有響度補償。

## 產物與套用

- 檔案放 `public/audio/voice/<sceneId>/<key>.mp3`。key 是 SHA-1(`speaker + "\n" + text`) 的前 12 個 hex。`manifest.json` 每筆是 `{"src","duration"}`。
- 套用人工挑選：`python scripts/colab/voice/produce/apply_picks.py --picks <json> --cand <dir> [--dry-run]`。套用後鎖定成 pin（`produce/pins.json` 與 `voice/pins/*.mp3`），以後重跑量產也不會覆蓋。
- 改完要跑 `node e2e/voice.mjs --preview`（推進、自動模式、紀錄重播、語音關閉時不請求）。

## 聽審重點（給 Neon 的 brief 要列）

每個聲音請它檢查並回報：

1. 音色一致性：新舊各給 1–5 分。
2. 情緒是否被壓平。
3. 發音問題：念錯字、縮寫、粵語腔、吞字、喘氣、怪尾音，列出 `key__cN`。
4. 每句挑最佳候選，寫成 `picks.json`。
5. 每個聲音的結論：「可以量產」或「需要調整什麼」。

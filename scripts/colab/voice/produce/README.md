# 量產語音（Qwen3-TTS VoiceDesign，口音 A、設計模式）

讀 `scripts/audio/voice-lines.json`（先 `node scripts/list-voice-lines.mjs`，以目前劇本為準）→ 依說話者／NPC 名牌選定案聲音 → 依表情與上下文產生情緒指令 → 12 句一批生成 → 全守門 → 失敗重抽 → 增量下載 → MP3 與 manifest。

```bash
PRODUCE_SMOKE=1 scripts/colab/voice/produce/run_produce.sh   # 煙霧測試：10 句，輸出到 /tmp/seo-journey-audio/voice-produce-smoke/public-voice
PRODUCE_VALIDATE=1 scripts/colab/voice/produce/run_produce.sh # 第四輪驗證集（validate_ids.json）：輸出到 /tmp/seo-journey-audio/voice-r4/work；之後 python3 produce/build_page_r4.py 產生單檔試聽頁
PRODUCE_R5=1 scripts/colab/voice/produce/run_produce.sh       # 第五輪小驗證（r5_ids.json 22 句）：輸出到 /tmp/seo-journey-audio/voice-r5/work；之後 python3 produce/build_page_r5.py r5 --work … --out …
scripts/colab/voice/produce/run_produce.sh                    # 量產：輸出到 public/audio/voice/<sceneId>/<key>.mp3 並更新 manifest.json（CU_BUDGET=7、每 20 分鐘印一行進度，預估超出預算就停在可續跑的狀態）
python3 scripts/colab/voice/produce/build_page_r5.py final --work /tmp/seo-journey-audio/voice-produce --out /tmp/seo-journey-audio/voice-final   # 人工抽查頁
```

| 檔案 | 作用 |
| --- | --- |
| `run_produce.sh` | 本機 driver：建 L4、環境準備、上傳、輪詢並增量下載、停 VM、呼叫 finalize |
| `produce.py` | VM 端：建 items、批次生成、守門、重抽、chunk 打包、續跑 |
| `emotion_map.json` / `emotion.py` | 表情＋上下文 → 情緒指令（可讀的對應表）；`tests_emotion.py` 檢查禁用字眼 |
| `speaker_map.json` | 說話者／NPC 名牌 → 聲音 |
| `finalize_produce.py` | 本機：WAV → MP3（−16.7 LUFS、TP ≤ −2 dBTP、淡入淡出）、重算 key 驗證、更新 manifest；第四輪起改用 `postprocess_r4.py` |
| `smoke_ids.json` / `validate_ids.json` | 煙霧測試 10 句／第四輪驗證集（`id@lowvoice` 是翔的聲音描述 A/B 變體，輸出在 `<scene>@lowvoice/`、不進 manifest） |
| `postprocess_r4.py` | 本機後處理 v4：−17.5～−16.0 LUFS（目標 −16.7）、TP ≤ −2 dBTP；短句／高峰值句先過溫和壓縮＋軟限幅 |
| `calibrate_anchors.py` / `build_page_r4.py` | 說話人錨點門檻校準（本機 CPU）／單檔內嵌音檔的試聽頁 |

共用的守門與預處理在 `../r3/r3_common.py`，聲音與門檻在 `../r3/voices_r3.json`，ASR 偏見白名單在 `../r3/asr_equiv.json`。

## 斷點續跑

- 本機 `<WORK>/raw/wav/**.json` 是「已完成」的唯一記錄；`<WORK>` 預設 `/tmp/seo-journey-audio/voice-produce`。
- 每個 chunk（72 句）完成就在 VM 打成 `packs/pack_NNNNN.tar`，driver 每分鐘輪詢並下載解壓到 `raw/`，所以 VM 被回收最多損失一個 chunk。
- 重跑 `run_produce.sh`：本機已完成的 id 以 `done.json` 上傳，VM 跳過；失敗的句子會用新的 seed 再試。
- 同一個 VM 內 `produce.py` 被中斷：state.json 記錄已完成，VM 有但本機沒有的句子會補打成 catch-up pack。

## ASR 權重快取

Paraformer／SenseVoice 第二輪從 ModelScope 下載約 16 分鐘。現在 `r3_common.Evaluator` 先走 Hugging Face（`hub="hf"`），失敗才退回 ModelScope；`setup_vm_r3.py` 另可把快取目錄打包成 `~/.cache/seo-journey-voice/asr-weights.tar`（`PACK_ASR_CACHE=1`，本機沒有快取時預設開啟），之後的 run 會自動上傳並解開。`USE_ASR_CACHE=0` 可停用。

## 失敗句與未列名 NPC

`<WORK>/report.json` 的 `failed` 列出重抽 `MAX_ATTEMPTS`（預設 6）次仍未通過的句子與原因，每個失敗句的 sidecar 在 `raw/failed/`（沒有音檔），最接近通過的 3 個 take 在 `raw/review/`（見下方「第四輪新增」；都不進 manifest，沒有語音時遊戲照常顯示文字）。新的 NPC 名牌若不在 `speaker_map.json`，暫用 `npc_fallback` 並列在 `unmapped_npc`，請人工指定。

## 第四輪新增

- **否定詞一律改正向**：`voices_r3.json`、`emotion_map.json` 不得含「不…／別…／沒有…」，`r3_common.negation_hits` 與兩個測試會掃描；`banned_hits` 不再放行「不破音」。
- **守門**：CER 改為無聲調拼音（`pypinyin`，VM 安裝清單已加；字元 CER 只記在 `cer_char`）；新增 `speaker`（與每個聲音的錨點 `anchors/<id>.mp3` 的 WavLM x-vector 相似度 ≥ `anchor_sim_min`）。量產時錨點要上傳到 VM 的 `/content/anchors/`（run_produce.sh 已處理）。
- **保留失敗 take**：每句最多 3 個「最接近通過」的失敗 take，64 kbps mp3，放 `raw/review/<scene>/<key>__f1..f3.mp3` ＋ `<key>.json`（含 ASR 轉寫與各項指標），一併隨 chunk 下載；`report.json` 的 `failed[]` 列出「全部 take 失敗」的句子、原因、每個 take 的結果與 review 檔名。
- **收斂版情緒指令**：保留表情基底與情緒、語速，只把音高壓在穩定音域（`emotion_map.json` 的 `soften`）。
- **「哎呀」開頭**：加「短促輕快、一帶而過」；英文縮寫與一般英文單字分開提示。
- 本機測試：`python3 r3/tests_r3_common.py`、`python3 produce/tests_emotion.py`、`bash r3/tests_colab_session.sh`（需要 numpy、opencc-python-reimplemented、pypinyin、soundfile）。

## 第五輪新增

- **pins**（`pins.json` ＋ `../pins/*.mp3`）：`<sceneId>/<key>` → 人工指定的音檔（mp3，單檔 < 200KB）。VM 端不生成，`finalize_produce.py` 直接採用，轉檔與響度照正式流程。要換版本：把新檔放進 `../pins/`、在 `pins.json` 加一筆即可。
- **全部 take 失敗的句子**：`finalize_produce.py` 用 `raw/review/<scene>/<key>__f1.mp3`（最接近的失敗版）頂替並寫進 `review_flags.json` 的 `needs_review`；若最接近的版本屬於硬失敗（粵語／非中文／偵測不到音高／過長）或 CER > 0.3，就不頂替、該句先不配音（`unvoiced`，遊戲本來就支援無語音）。
- **人工複核清單** `review_flags.json`：`needs_review`、`unvoiced`、`english_warn`（全大寫縮寫或檔名／網域在轉寫裡找不到對應）、`tail_la_as_le`（句尾「啦」被聽成「了」，視為可接受）、`pinned`。
- **守門變更**：`lead` 只記錄不擋；含英文詞的句子改成「中文片段依序對齊、英文詞前後不能多插字」（`cer_edge`）；句尾啦／了；去標點 ≤ 1 字的句子跳過語種、F0、說話人守門；`speaker_map.json` 的 `npcs.<名牌>.f0` 可覆寫單一 NPC 的 F0 區間（天文社社長 [125,310]）。
- **送進 TTS 的文字**：姊→姐、牠→它、祂→他（OpenCC 不轉）；句首「哎呀，／哎呀……」→「哎呀！」；英文檔名網域的「.」展開成「點」（`voices_r3.json` 的 `dot_style`，r5 小驗證用 ASR 比較後選「點」）。
- **driver**：`CU_BUDGET`（預設 7）、`PROGRESS_EVERY_MIN`（預設 20）；`PRODUCE_R5=1` 跑小驗證集。
- 本機測試：`python3 r3/tests_r3_common.py`、`python3 produce/tests_emotion.py`、`python3 produce/tests_produce.py`（798 句乾跑，不需 GPU）、`python3 produce/tests_finalize.py`、`bash r3/tests_colab_session.sh`；Python 需要 numpy、opencc-python-reimplemented、pypinyin、soundfile、ffmpeg。

## 第六輪新增（補抽 22 句＋人耳挑選＋套用腳本）

Gemini 實聽第五輪 147 檔，挑出要重抽的句子（縮寫念錯、www 漏念、音高刺耳、嘆氣拖沓、「哎呀」開頭）。自動守門抓不到這些，所以做法是：多生成候選 → 人耳挑 → 腳本套用。

```bash
python3 scripts/colab/voice/produce/r6_plan.py                      # 重產 r6_plan.json（22 句的送字方案、情緒指令、F0／時長上限）
PYTHON=<有 numpy／opencc／pypinyin 的 python> COLAB_GPU_FALLBACK=L4,A100,T4 CU_BUDGET=1.2 scripts/colab/voice/produce/run_r6.sh   # Colab 生成候選 → /tmp/seo-journey-audio/voice-r6/{work,cand}
python3 scripts/colab/voice/produce/build_page_r6.py --cand /tmp/seo-journey-audio/voice-r6/cand --out /tmp/seo-journey-audio/voice-r6   # 單檔試聽頁 index.html
python3 scripts/colab/voice/produce/apply_picks.py --picks picks.json --dry-run   # 驗證；拿掉 --dry-run 才寫入 public／pins／manifest／review_flags
```

| 檔案 | 作用 |
| --- | --- |
| `r6_plan.py` / `r6_plan.json` | 22 句的計畫：分類、送字方案（哎呀句 3～4 種）、情緒指令（含第二階音高指令）、F0 上限、時長上限（同角色同字數現行成品中位數 × 1.6；sq-h3 固定 5.5 s） |
| `produce_r6.py` | VM 端：輪次制生成、縮寫樣式 A/B、守門＋時長守門、補位、增量 pack；`r6_fakes.py` 是測試用的假 TTS／評測器 |
| `run_r6.sh` | driver（L4 優先）：CU 預算守門（≥ 預算 − 0.12 就放 STOP 檔）、停 VM、呼叫 finalize_r6；不使用任何 token |
| `finalize_r6.py` | 候選 WAV → `cand/<scene>/<key>__cN.mp3`（正式後處理）＋ `cand/_src/…`（128 kbps，< 200KB，之後當 pin） |
| `build_page_r6.py` | 單檔試聽頁（mp3 base64 內嵌、< 6MB、可勾選並產生 picks.json） |
| `apply_picks.py` | 套用 `picks.json`（`{"<sceneId>/<key>": "c2" \| "keep"}`），見檔頭說明；驗證全部通過才一次寫入 |

- **文字前處理**（`r3_common.prep_text`）：全大寫縮寫（SEO、AEO、GEO、LCP、INP、CLS、FAQ）與 `www` 逐字母展開（`voices_r3.json` 的 `acronym_style`：`space`＝`S E O`、`comma`＝`S、E、O`）；連續驚嘆號 `！！→！`；省略號之後句首殘留的孤立標點移除。拼音 CER 對「著／着」放寬（zhe／zhuo／zhu／zhao）；`cer_detail(..., lead_ignore=True)` 忽略轉寫開頭最多 3 個語氣詞字（哎呀、欸呀…）。
- 本機測試：`python3 r3/tests_r3_common.py`、`produce/tests_emotion.py`、`tests_produce.py`、`tests_finalize.py`、`tests_r6.py`、`tests_apply_picks.py`、`tests_r6_e2e.py`（約 1.5 分鐘，跑完整離線管線）、`bash r3/tests_colab_session.sh`。

## 第七輪新增（festival 三句句首 SEO）

SEO 在**句首**時 TTS 念成「四歐／思歐／CO」。5 種送字方案比較（`S-E-O`／`S. E. O.`／`S，E，O`，以及「本次的，」「嗯，」前綴再裁切），結果與限制見 `docs/voice-casting.md` §14。

```bash
python3 scripts/colab/voice/produce/r7_plan.py                      # 產生 r7_plan.json（3 句 × 5 方案，每個 3 個候選）
PYTHON=<有 numpy／opencc／pypinyin 的 python> COLAB_GPU_FALLBACK=L4,A100,T4 CU_BUDGET=0.5 scripts/colab/voice/produce/run_r7.sh   # → /tmp/seo-journey-audio/voice-r7/{work,cand,index.html 的原料}
python3 scripts/colab/voice/produce/build_page_r7.py --cand /tmp/seo-journey-audio/voice-r7/cand --out /tmp/seo-journey-audio/voice-r7   # 單檔試聽頁
python3 scripts/colab/voice/produce/apply_picks.py --picks picks.json --cand /tmp/seo-journey-audio/voice-r7/cand --dry-run              # 驗證；拿掉 --dry-run 才寫入
# 補跑指定方案（第一次的 pre／um 因為 to16k 漏傳 sr 全部例外）：
R7_SCHEMES=pre,um R7_TAG=_2 R7_TAKE_OFFSET=100 scripts/colab/voice/produce/run_r7.sh
```

| 檔案 | 作用 |
| --- | --- |
| `r7_plan.py` / `r7_plan.json` | 3 句 × 5 方案的送字、情緒指令（沿用第六輪）、F0／時長上限 |
| `produce_r7.py` | VM 端：生成 → 裁切方案先 `lead_trim.trim_prefix`（被裁掉的前綴段另做 ASR，含字母＝切到 S）→ 第六輪全部守門＋句首守門（ASR 開頭必須是 SEO）→ 每個方案的成功率統計；一個方案試滿 2 輪都沒有句首念對就放棄；`R7_SCHEMES`／`R7_TAKE_OFFSET` |
| `../r3/lead_trim.py` | 前綴裁切（numpy only）：靜音間隙偵測、切點在間隙正中央、回報間隙與兩側餘裕 |
| `finalize_r7.py` | 每句留 3 個最好的候選（通過守門 → 方案成功率 → CER → 說話人；同方案最多 2 個；只收句首念對的），轉 mp3＋`_src`＋`_raw`（裁切前原檔，不去靜音）；合併 `report*.json` |
| `build_page_r7.py` | 單檔試聽頁：各方案成功率表、每個候選的方案／ASR／裁切點／波形圖／裁切前原檔，可勾選產生 picks.json |

- **正式規則**：`voices_r3.json` 的 `lead_acronym_style: "dash"`（句首的 SEO 寫成 `S-E-O`），`prep_text(…, lead_acro="dash")`；`gate(…, head_token="SEO")` 要求 ASR 開頭是 SEO（`produce.py` 對句首是 SEO 的句子自動帶入）。
- **driver 的 CU**：生成結束後輪詢 exec 偶爾等滿 90 秒逾時，VM 會多開約 5 分鐘（≈ 0.1 CU），`CU_BUDGET` 要預留。
- 本機測試：`python3 r3/tests_r3_common.py`、`produce/tests_r7.py`、`produce/tests_produce.py`；第六輪的 `tests_r6.py`／`tests_apply_picks.py`／`tests_produce.py` 在第六輪套用後已改成不依賴「現行 manifest 與 pins 還是第五輪狀態」。

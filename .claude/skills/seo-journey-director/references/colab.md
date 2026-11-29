# Colab 使用與顯卡協調

## 開工前必查

```bash
colab sessions   # 有沒有 GPU 正在跑、是誰的
colab usage      # 餘額、每小時用量、Active assignments
```

- **帳號同時只能占一台 GPU**。別人的 session 在跑時，新開的會失敗或一直排隊。
  - 導演派工前先排好順序：兩個都要 GPU 的任務不要同時開跑。可以讓其中一個先做本機（CPU）的部分，例如立繪的虹膜色彩匹配。
  - 在 brief 裡告訴子代理目前誰占著 GPU、大約何時釋出，並要求它用前景迴圈等待：每 60 秒查一次 `colab sessions`，最多 60 分鐘，超時就停下回報。
- 每個任務用自己的 session 名稱與 `--config` 狀態檔（例如 `colab --config /tmp/seo-journey-audio/colab-voice-clone.json ...`），開機前先確認自己的 session 是否已存在；已存在就沿用，不重複開機。
- **只能 stop 自己建立的 session**。導演確認是孤兒 session（任務已結束、沒人在用）才可以 stop。

## 換卡

- `COLAB_GPU_FALLBACK` 預設 `L4,A100,T4`：同一張卡連續 2 次沒卡就換下一張。T4 用 fp16，其他用 bf16。
- 「Service Unavailable」或沒卡時，不要乾等，直接換卡。

## CU 計算

- 預算要從「拿到 VM 的那一刻」的餘額起算。排隊期間別人的 session 也在扣餘額，用腳本開始時的餘額算會灌水；實際案例是等了 40 分鐘，被誤算成用了 1.21 CU。
- driver 要支援 `RESUME=1`（沿用既有 session），以及 `CU_BASE_OVERRIDE`（中途接手時手動指定起算餘額）。
- 中止 driver 時，若要保留 VM，用 `kill -9`；正常 kill 會觸發 EXIT trap 關機。

## 穩定性

- `colab exec` 偶爾會無限期不返回。輪詢和下載都要包一層硬逾時（`scripts/colab/voice/r3/colab_session.sh` 的 `Ct <秒>`）。
- VM 端程式寫 log 與增量結果。本機 driver 每 45 秒輪詢，並支援中斷後續跑、增量下載。
- 結束時 driver 的 EXIT trap 一定要 `colab stop`，最後再跑一次 `colab sessions` 確認 `No active sessions`。

## 歷次花費參考

| 工作 | CU |
|---|---|
| 背景音樂 v2（ACE-Step） | 約 4 |
| 語音第 3、4、5、6、7 輪 | 1.88／0.78／2.54／0.96／0.57 |
| 聲音複製試產（216 take） | 0.86 |
| 立繪 10 張兩輪 | 約 2.2 |
| 預估：全量 798 句複製量產 | 約 2 |

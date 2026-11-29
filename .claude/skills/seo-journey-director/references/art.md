# 立繪表情修圖

詳細紀錄在 `docs/art-requests.md` §8。

## 規格

- 檔案：`public/art/<角色>/<表情>.webp`，600×1000 透明 WebP。
- 表情：normal、smile、happy、sad、angry、blush、surprised、think。sensei 只有 normal、smile、sad、think。
- 轉檔用 `scripts/process-art.mjs`，檢查用 `npm run art:check`（71/71）。

## 修圖流程（以該角色 normal 為底，只重畫臉）

1. 先把基準圖（normal，加上使用者認可的表情）和問題圖並排，臉部放大 2 倍，逐項確認問題：瞳色、瞳孔形狀、眼型、線條粗細、左右對稱、雜訊、表情是否讀得懂。
2. 在 Colab 上用 L4 跑 `cagliostrolab/animagine-xl-4.0`（CreativeML Open RAIL++-M，可商用）做**只限臉部**的局部重繪（inpainting）：
   - 只動眉、眼、嘴、紅暈，頭髮、身體、外輪廓不動。
   - 眼鏡框這類固定配件要鎖定，直接沿用原圖。
3. 畫風跑掉時，加 `h94/IP-Adapter` SDXL Plus（Apache-2.0），以 normal 的臉部當風格參考，ip 權重約 0.38–0.45。
4. **瞳色校正**：重繪後在虹膜遮罩內做 CIE LAB 色彩匹配，並把 normal 的虹膜漸層與高光移植回去。這一步在本機 CPU 就能做，不需要 GPU。目標是虹膜 ΔE < 8，實際做到 0.6–2.7。
5. 驗收數據：
   - 外框 0px 偏移、Alpha 0 差異。
   - 每張的 ΔE。
   - 2 倍臉部並排圖。
   - 單檔 base64 審查頁（基準、舊圖、新圖）。

## 常見瑕疵（使用者與導演抓到的）

- 瞳色漂移：天藍變紫、靛藍、偏黃。
- 瞳孔變成星星，或縮成小點。
- 線條變粗、像換了一個畫師。
- 左右眼大小不一。
- 臉頰的淚滴位置怪。
- 瀏海上出現灰色亂線。
- 表情讀錯：sad 看起來像想睡或生氣，think 看起來像 sad。

## 每個表情的要求

| 表情 | 要求 |
|---|---|
| angry | 皺眉、嘴抿 |
| blush | 臉紅、眼神害羞避開 |
| happy | 開心笑，可以張嘴 |
| sad | 八字眉、嘴角下垂；可以有少量淚，但位置要自然 |
| smile | 溫和、閉口微笑 |
| surprised | 睜大眼，但瞳孔維持正常大小；嘴微張 |
| think | 嘴平直、視線偏向一側 |

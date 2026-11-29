# 立繪表情修圖

詳細紀錄在 `docs/art-requests.md` §8。

## 規格

- 檔案：`public/art/<角色>/<表情>.webp`，600×1000 透明 WebP。
- 表情：normal、smile、happy、sad、angry、blush、surprised、think。sensei 只有 normal、smile、sad、think。
- 轉檔用 `scripts/process-art.mjs`，檢查用 `npm run art:check`（71/71）。

## 可重用管線：`scripts/colab/art/`

整套（規格檔、遮罩、Colab driver、虹膜校正、驗收、單檔審查頁）都在 `scripts/colab/art/`，**不要再去 /tmp 撈舊腳本**。用法、參數與遮罩作法見 `scripts/colab/art/README.md`；角色設定放 `scripts/colab/art/specs/<角色>.json`（已有 `kuro.json`）。重點經驗：

- **眼睛／眉毛要大改時，先用位移變形 `warp_expr.py`，不要讓 SDXL 重畫眼睛**：kuro shock 被 SDXL 重畫成圓眼細線後使用者說「不是同個人」；改成位移場從 normal 搬像素後眼線重合 F1 0.78→0.94。SDXL 只留給嘴與小範圍接縫（strength 0.35–0.5）。位移拉大後要檢查「眉眼之間」有沒有糊掉的褐色暈染、下眼瞼有沒有變雙層帶（用 `clean` 區段與剛性平移解決，並量拉伸區 Laplacian 變異數，與 normal 同區比較）。細節見 `scripts/colab/art/README.md` 開頭。
- 表情差距大（例如驚訝要睜大眼）且一定要用 SDXL 時，`strength` 要 0.88–1.0、`ip_scale` 降到 0.2，否則 IP-Adapter 會把表情拉回 normal。
- 眉眼／嘴／汗滴拆成不同遮罩，各自挑最好的候選再 `postprocess.py combine`，比一個遮罩一次畫完穩。
- 灰瞳的候選常整顆偏淡、自動偵測會抓不到：用 `combine --ellipse` 手動指定虹膜橢圓再做 LAB 匹配。
- 在 Apple Silicon 的 Rosetta shell 要用 `arch -arm64 /usr/bin/python3`。
- 每次修圖前先備份舊圖（`process-art.mjs` 會覆蓋 `public/art`），審查頁才有「舊圖」可放。
- 驗收：外框 0px、Alpha 0 差異（以 normal 為底合成，Alpha 直接取 normal）、虹膜 ΔE < 8、眼部身分指標（眼線重合 F1、線條粗細比，`compare_2x.py` 內建）、2× 並排、單檔 base64 審查頁（含落選候選）。
- 重產表情一律以 normal 為底，**不要以舊的問題圖當底**（sad 以舊 sad 為底累積了鼻樑斷線與陰影塊）。

## 修圖流程（以該角色 normal 為底，只重畫臉）

1. 先把基準圖（normal，加上使用者認可的表情）和問題圖並排，臉部放大 2 倍，逐項確認問題：瞳色、瞳孔形狀、眼型、線條粗細、左右對稱、雜訊、表情是否讀得懂。
2. 在 Colab 上用 L4 跑 `cagliostrolab/animagine-xl-4.0`（CreativeML Open RAIL++-M，可商用）做**只限臉部**的局部重繪（inpainting）：
   - 只動眉、眼、嘴、紅暈，頭髮、身體、外輪廓不動。
   - 眼鏡框這類固定配件要鎖定，直接沿用原圖。
   - 髮束、帽緣等不能動的區域放進遮罩的 `protect`。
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
| shock（kuro，已改位移版） | 兩眼一致睜大、瞳孔正常、眉上揚、自然張嘴，可有一顆汗滴 |
| smug（kuro） | 閉口或微露齒的單邊嘴角上揚壞笑，眼神銳利微瞇 |

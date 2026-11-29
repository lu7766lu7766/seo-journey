# 立繪表情修圖管線（Colab inpainting＋本機虹膜校正）

以角色的 `normal.webp` 為底，**只重畫臉**（眉、眼、嘴、汗滴等），帽子／頭髮／身體／外輪廓逐像素沿用原圖。
模型皆為公開模型，**不需要任何 token**：

- `cagliostrolab/animagine-xl-4.0`（CreativeML Open RAIL++-M，可商用）— SDXL inpainting
- `h94/IP-Adapter` SDXL Plus（Apache-2.0）— 以 normal 臉部當風格參考（`ip_scale` 越高越像 normal，也越不容易改表情；大幅改眼型時用 0.2）

> macOS Apple Silicon 若 shell 跑在 Rosetta（`arch` 顯示 `i386`），下面的 Python 都要用 `arch -arm64 /usr/bin/python3`（系統 Python 3.9 已裝 Pillow、numpy）。

## 檔案

| 檔案 | 用途 |
|---|---|
| `specs/<角色>.json` | 一個角色的全部設定：臉部裁切框、虹膜偵測視窗、遮罩幾何、各輪候選參數。新角色複製 `kuro.json` 改座標即可 |
| `warp_expr.py` | **身分優先的首選作法**：用位移場（liquify）把 normal 的眼／眉／嘴「搬動」做表情，眼線、虹膜、高光仍是 normal 原像素；規格檔 `warps` 區段 |
| `candidate_sheet.py` | 落選候選比較板（臉部 2×，標 ΔE／眼部 SSIM／線條重合） |
| `prepare_inputs.py` | 依規格檔產出 1024 裁切圖、inpaint 遮罩、合成遮罩、遮罩預覽圖、`prep.tar.gz`、`tasks_<輪>.json` |
| `colab_inpaint.py` | VM 端：讀 tasks 生成候選（可續跑、略過已完成） |
| `run_colab.py` | 本機 driver：等 GPU → 開 session → 上傳 → 生成 → 下載 → 停機（硬逾時、重試、CU 起算） |
| `postprocess.py` | `sheets`：貼回＋虹膜 LAB 匹配＋2× 候選比較板；`combine`：眼／嘴／汗滴各取不同候選分區合成；`pick`：存成最終 PNG＋`sources.json` |
| `compare_2x.py` | 驗收：外框偏移、Alpha 差異、虹膜 ΔE、normal｜舊｜新 2× 並排圖 |
| `build_review_html.py` | 單檔 base64 審查頁（硬性要求：圖片全部內嵌，不可相對路徑） |
| `art_lib.py` | 共用：遮罩幾何、LAB、灰瞳／有色瞳偵測、ΔE、虹膜 LAB 匹配 |

## 先選作法：位移變形優先，SDXL 重畫只用在嘴／小範圍

- **眼睛、眉毛要大改（睜大、八字眉）時先用 `warp_expr.py`**：SDXL 即使 strength 只有 0.3 也會把眼線畫細、虹膜變淡、眼型變圓（kuro shock 因此「不像同一個人」）。位移場只搬 normal 的像素，身分不掉。
- 眼線有斜度時，`warps` 的關鍵幀用剪切座標 `v = y - slope*(x - x_outer)`（`slope` 由眼線量，例：kuro 左眼 0.15、右眼 -0.27）；每個關鍵幀 `[v, 外側位移, 內側位移]`，**相鄰關鍵幀的位移差必須 < 兩列的距離**（斜率 > 1 會壓扁線條）。
- 髮束／帽緣用 `warp_protect` 遮罩的 `protect` 鎖住，`protect_blur` 設 6，才不會在邊界撕裂；位移視窗的內側端點要避開被鎖的髮束（`x_inner` 往外縮、`taper` 淡出）。
- **位移拉大時，眉與眼瞼之間被拉伸的皮膚會糊成褐色暈染**：在眼規格加 `clean`（拉伸區 `v_top`～`v_bot`、`x_range` 避開髮絲邊緣與眼白），`warp_expr.py` 會把褐色像素換成乾淨膚色漸層、讓眉毛下緣與眼瞼上緣變銳利；粗的眼瞼線用兩個相同位移的關鍵幀整條平移，不要跨在拉伸段（否則下眼瞼會變成模糊的雙層深色帶）。`compare_2x.py --zone 表情=新圖遮罩,normal遮罩 --prev 表情=上一版` 會量拉伸區的 Laplacian 變異數（越大越銳利），與 normal 同區比較。
- 變形後仍需要生成的部分（嘴線、位移留下的接縫）才用 SDXL：遮罩小、`strength` 0.35–0.5、`ip_scale` 0.35–0.5（IP 參考 normal）；`spec_warp.json`（`warp_expr.py` 的輸出）把每個變形結果列為 `bases`，task 的 `init` 就能用 `shock_f` 這類名稱。
- 驗收多一項**眼部身分指標**（`compare_2x.py` 內建）：以虹膜中心對齊後的 SSIM、眼線重合 F1、線條粗細比（< 0.7 代表被畫得太細）。

```bash
# 位移變形 → 候選＋spec_warp.json（含各變體的 bases）
$PY scripts/colab/art/warp_expr.py --spec $SPEC --expr shock --out-dir $W/warps
# 其後的 prepare_inputs／postprocess 改用 --spec $W/warps/spec_warp.json
```

## 流程（以 kuro 為例）

```bash
W=/tmp/seo-journey-art/kuro/work
PY="arch -arm64 /usr/bin/python3"
SPEC=scripts/colab/art/specs/kuro.json

# 0. 先把舊圖備份（process-art 會覆蓋 public/art）
mkdir -p /tmp/seo-journey-art/kuro/old && cp public/art/kuro/*.webp /tmp/seo-journey-art/kuro/old/

# 1. 準備輸入＋看遮罩預覽（$W/masks/mask_preview.png：紅＝送 SDXL、藍＝合成回去）
$PY scripts/colab/art/prepare_inputs.py $SPEC --out $W --round r1

# 2. Colab：先 colab sessions / colab usage 確認沒人占 GPU（帳號同時只能一台）
$PY scripts/colab/art/run_colab.py run --work $W --tasks tasks_r1.json \
    --session kuro-redraw --config /tmp/seo-journey-art/kuro/colab-kuro.json --keep   # 之後還要跑下一批才加 --keep
mkdir -p $W/r1_out && tar xzf $W/tasks_r1_out.tar.gz -C $W/r1_out

# 3. 本機：貼回、虹膜 LAB 匹配、2× 候選比較板（$W/sheets/）
$PY scripts/colab/art/postprocess.py sheets --spec $SPEC --work $W --out-dir $W/r1_out/art_out --round r1

# 4. 挑候選。眼／嘴／汗滴要取自不同候選 → combine（遮罩彼此不重疊）
$PY scripts/colab/art/postprocess.py combine --spec $SPEC --work $W --name shock \
    <眼候選>@shock_eyes <嘴候選>@shock_mouth <汗滴候選>@shock_sweat
$PY scripts/colab/art/postprocess.py pick --spec $SPEC --work $W --round r1 shock=combined:shock smug=<候選名> "sad=<候選名>=>sad_candidate"   # =>名稱_candidate 只另存、不進 sources.json
# → $W/final/kuro_<表情>.png 與 $W/sources.json

# 5. 轉 600×1000 透明 WebP（Alpha 沿用 normal）
node scripts/process-art.mjs $W/sources.json

# 6. 驗收數據＋2× 並排圖，再做審查頁
$PY scripts/colab/art/compare_2x.py --spec $SPEC --old-dir /tmp/seo-journey-art/kuro/old --out-dir $W/verify \
    shock=public/art/kuro/shock.webp smug=public/art/kuro/smug.webp
$PY scripts/colab/art/build_review_html.py --config <review.json> --out <單檔.html>

# 7. 最後一定 stop，並確認沒有殘留 session
colab --config /tmp/seo-journey-art/kuro/colab-kuro.json stop -s kuro-redraw && colab sessions
npm run art:check && npm run typecheck && npx vitest run
```

## 規格檔怎麼寫

```jsonc
{
  "char": "kuro",
  "crop": [100, 175, 460, 535],          // 600×1000 上的 360×360 臉部裁切，放大成 1024 送 SDXL
  "face_zoom": [130, 170, 400, 440],     // 2× 比較圖的臉部框
  "bases": { "normal": "public/art/kuro/normal.webp", "sad": "public/art/kuro/sad.webp" },
  "iris": { "mode": "gray", "windows": [[x0,y0,x1,y1], [..]], "lum": [58, 125] },   // 每隻眼一個偵測視窗
  "masks": {
    "shock_eyes": {
      "base": "normal",
      "add":     [["ellipse", x0, y0, x1, y1], ["rect", ...], ["polygon", [[x,y], ...]]],   // 要重畫的區域（600×1000 座標）
      "protect": [["polygon", [[x,y], ...]], ["rect", 0, 0, 600, 250]]                      // 一律不動（髮束、帽緣…）
    }
  },
  "rounds": { "r1": [ { "expr": "shock", "mask": "shock_eyes", "init": "normal", "ip": "normal",
                        "ip_scale": 0.2, "guidance": 6.8, "steps": 30,
                        "prompt": "...", "neg": "...", "strengths": [0.88, 0.95], "seeds": [401, 402] } ] }
}
```

### 遮罩怎麼做

1. 用 2×～8× 放大的格線圖量座標（臉很小時，眼睛只有 45×18 px，先放大再量）。
2. `add` 畫「要重畫」的橢圓／多邊形：眉＋眼用一組（上緣要含眉毛抬高的空間）、嘴用一組、汗滴／紅暈各自一組。**不同部位拆成不同遮罩**，才能 `combine` 各取最佳候選。
3. `protect` 把兩眼之間垂下的瀏海、帽緣、額頭髮絲圈起來（歸零）。一律加 `["rect", 0, 0, 600, <帽緣下緣>]`。
4. `prepare_inputs.py` 的預覽圖看紅／藍遮罩有沒有蓋到不該動的髮絲或外輪廓，調到乾淨為止。
5. 合成用 600×1000 的羽化遮罩（2.5px）貼回 normal，Alpha 直接取 normal → 外框 0px 偏移、Alpha 0 差異。

### 參數經驗

- 只改嘴型：`strength` 0.6–0.8、`ip_scale` 0.38 就夠。
- 要大幅改眼型／眉型（例如驚訝睜大眼）：`strength` 0.88–1.0、`ip_scale` 0.2，並在負面提示放 `angry, furrowed brows, narrowed eyes, tiny pupils`。IP-Adapter 以 normal 為參考時會把表情拉回 normal。
- prompt 與 negative 各 ≤ 77 token（`colab_inpaint.py` 會先檢查，超過直接報錯）。
- 候選檔名不含 `ip_scale`：同一組 `expr/mask/strength/seed` 只要 `ip_scale` 不同就會撞名（colab_inpaint 會跳過已存在的），要比 IP 強度請改 `expr` 名稱。
- 先跑一批廣掃（每個部位 2 個 seed × 2–3 個 strength），本機看 2× 比較板，再在**同一個 session**（`--keep`）補第二批；最後一批不加 `--keep`。

### 虹膜校正

- 灰瞳（`mode: "gray"`）：先以亮度區間（`lum`）找虹膜核心（最大連通區塊），再往外長進相鄰較淡的灰色像素（`grow_hi`），不長進鞏膜。
- 有色瞳（`mode: "chroma"`）：`b > r + chroma_gap`。
- 候選虹膜被判錯（例如整顆很淡）時，用 `postprocess.py combine --ellipse "cx,cy,rx,ry;cx,cy,rx,ry"` 手動指定兩顆虹膜橢圓（與 `windows` 同順序）。
- ΔE ＝ 雙眼虹膜像素的 CIE LAB 平均與 normal 的距離，目標 < 8。

## Colab 規則（摘要，完整見 `.claude/skills/seo-journey-director/references/colab.md`）

- 同一帳號同時只能一台 GPU：先 `colab sessions`／`colab usage`；等不到就退出碼 42，不要「之後再試」。
- 用專屬 session 名稱與 `--config` 狀態檔；只 stop 自己的 session。
- CU 從「拿到 VM」的餘額起算；`colab exec` 偶爾不返回，driver 已包硬逾時＋重試。
- L4 約 10 秒／張（1024 inpaint＋IP-Adapter，30 步）；載入模型約 2 分鐘。38 張一批約 0.3–0.5 CU。

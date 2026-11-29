#!/usr/bin/env python3
"""單檔審查頁（所有圖片 base64 內嵌，不含任何相對路徑）。

  arch -arm64 /usr/bin/python3 scripts/colab/art/build_review_html.py --config review.json --out page.html

review.json：
{
  "title": "...", "subtitle": "...", "spec": "specs/kuro.json",
  "stats": "path/to/stats.json",                       # compare_2x.py 的輸出（選配）
  "compare_sheet": "path/to/compare_2x.png",           # 選配
  "extra_sheets": [{"title": "...", "note": "...", "path": "candidate_sheet.py 的輸出"}],   # 選配：落選候選
  "reference": {"label": "normal 基準", "path": "..."},
  "sections": [
    {"title": "shock", "status": "...", "old_note": "...", "new_note": "...",
     "items": [{"label": "舊 shock", "path": "...", "tone": "old|new|ref|cand"}, ...]}
  ]
}
每個 item 會同時內嵌「全身」與「臉部 2×」兩張圖。
"""
import argparse
import base64
import html
import io
import json
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from art_lib import flat_on, load_spec  # noqa: E402


def b64_png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def full_uri(path):
    im = Image.open(path).convert("RGBA")
    return b64_png(flat_on(im, (170, 175, 185)).resize((300, 500), Image.LANCZOS))


def face_uri(path, zb):
    im = Image.open(path).convert("RGBA")
    f = flat_on(im, (170, 175, 185)).crop(tuple(zb))
    return b64_png(f.resize((f.width * 2, f.height * 2), Image.LANCZOS))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cfg = json.load(open(a.config, encoding="utf-8"))
    spec = load_spec(cfg["spec"])
    zb = spec["face_zoom"]
    stats = json.load(open(cfg["stats"])) if cfg.get("stats") and os.path.exists(cfg["stats"]) else {}
    esc = html.escape
    tone_css = {"ref": "#78e1ff", "old": "#ffa078", "new": "#78ffa0", "cand": "#ffd966"}

    def ident_cells(v):
        o, n = v.get("identity_old"), v.get("identity_new")
        if not o or not n:
            return "<td>-</td><td>-</td><td>-</td>"
        return "".join(f"<td>{o[k]} → <b class='ok'>{n[k]}</b></td>" for k in ("ssim", "edge_f1", "line_ratio"))

    def zone_cell(v):
        z = v.get("zone_lapvar")
        if not z:
            return "<td>-</td>"
        prev = f"；上一版 {z['prev']}（{z['prev_ratio']}×）" if "prev" in z else ""
        return f"<td><b class='ok'>{z['new']}／{z['normal']} = {z['ratio']}×</b>{prev}</td>"

    def item_html(it):
        c = tone_css.get(it.get("tone", "ref"), "#ddd")
        return (f'<figure><div class="lbl" style="color:{c}">{esc(it["label"])}</div>'
                f'<img class="face" src="{face_uri(it["path"], zb)}" alt="">'
                f'<img class="full" src="{full_uri(it["path"])}" alt=""></figure>')

    parts = [f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>{esc(cfg['title'])}</title><style>"
             "body{margin:0;background:#0f1219;color:#e8ecf5;font:15px/1.6 -apple-system,'PingFang TC',sans-serif;padding:24px 16px}"
             "h1{font-size:22px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px;border-bottom:1px solid #2a3142;padding-bottom:6px}"
             ".sub{color:#9aa4b8;margin-bottom:18px}.row{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start}"
             "figure{margin:0;background:#171c28;border:1px solid #2a3142;border-radius:10px;padding:10px}"
             ".lbl{font-weight:600;margin-bottom:6px}img{display:block;max-width:100%}img.face{width:min(540px,86vw);margin-bottom:8px}img.full{width:150px}"
             ".note{color:#b8c1d6;margin:6px 0}.ok{color:#78ffa0}.bad{color:#ff8a8a}table{border-collapse:collapse;margin:8px 0}"
             "td,th{border:1px solid #2a3142;padding:4px 10px;text-align:right}th{background:#171c28}td:first-child,th:first-child{text-align:left}"
             "img.sheet{max-width:100%;border-radius:8px;border:1px solid #2a3142}</style></head><body>"]
    parts.append(f"<h1>{esc(cfg['title'])}</h1><div class='sub'>{esc(cfg.get('subtitle', ''))}</div>")
    if stats:
        parts.append("<h2>驗收數據</h2><table><tr><th>表情</th><th>虹膜 ΔE（&lt; 8）</th><th>外框偏移 px</th><th>Alpha 差異 px</th><th>眼部 SSIM 舊→新</th><th>眼線重合 F1 舊→新</th><th>線條粗細比 舊→新</th><th>眉眼間拉伸區銳利度（Laplacian 變異數，新／normal；上一版）</th><th>檔案大小 bytes</th></tr>")
        for k, v in stats.items():
            ok = v["iris_dE"] < 8
            parts.append(f"<tr><td>{esc(k)}</td><td class='{'ok' if ok else 'bad'}'>{v['iris_dE']}</td><td>{v['shift_px']}</td>"
                         f"<td>{v['alpha_diff']}</td>{ident_cells(v)}{zone_cell(v)}<td>{v['bytes']:,}</td></tr>")
        parts.append("</table>")
    ref = cfg.get("reference")
    if ref:
        parts.append("<h2>基準</h2><div class='row'>" + item_html({**ref, "tone": "ref"}) + "</div>")
    for sec in cfg["sections"]:
        parts.append(f"<h2>{esc(sec['title'])}</h2>")
        if sec.get("status"):
            parts.append(f"<div class='note'>{esc(sec['status'])}</div>")
        if sec.get("old_note"):
            parts.append(f"<div class='note'><b>舊圖瑕疵：</b>{esc(sec['old_note'])}</div>")
        if sec.get("new_note"):
            parts.append(f"<div class='note'><b>新圖：</b>{esc(sec['new_note'])}</div>")
        parts.append("<div class='row'>" + "".join(item_html(i) for i in sec["items"]) + "</div>")
    for sh in cfg.get("extra_sheets", []):  # 落選候選比較板等
        parts.append(f"<h2>{esc(sh['title'])}</h2><div class='note'>{esc(sh.get('note', ''))}</div><img class='sheet' src='" + b64_png(Image.open(sh["path"]).convert("RGB")) + "' alt=''>")
    if cfg.get("compare_sheet"):
        parts.append("<h2>2× 臉部並排（normal ｜ 舊 ｜ 新）</h2><img class='sheet' src='" + b64_png(Image.open(cfg["compare_sheet"]).convert("RGB")) + "' alt=''>")
    parts.append("</body></html>")
    out = "".join(parts)
    assert "src=\"data:" in out or "src='data:" in out
    assert " src=\"/" not in out and " src=\"." not in out and "src='/" not in out
    open(a.out, "w", encoding="utf-8").write(out)
    print(f"saved {a.out} ({len(out) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()

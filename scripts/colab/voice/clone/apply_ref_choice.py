"""套用使用者在 A/B 試聽後選定的參考句（2026-11-29）：mirai_A → mirai_1 r1t2、npc_boy_A → npc_boy ref；其餘聲音維持現行錨點（不用「收緊頭尾」版）。

更新：clone/refs.json、clone/refs/<voice>.flac、anchors/<voice>.mp3（48 kbps，供舊設計管線的 WavLM 守門與給人聽）、anchors/anchors.json（anchor_source、changed 欄位；WavLM 校準統計失效，標 null）。
可重複執行（冪等）。用法：python3 apply_ref_choice.py
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "produce"))
DATE = "2026-11-29"
CHOICE = {  # 聲音 → (A/B 的 arm, 原因)
    "mirai_A": ("mirai_A@alt1", "原錨點（mirai_4「我一直怕，自己只是別人內容的複製品」）帶恐懼氣音，複製後開心句像要哭；使用者聽過 A/B 後選定 mirai_1 r1t2（冷靜、無氣音）"),
    "npc_boy_A": ("npc_boy_A@alt1", "原錨點（npc_boy_1「週六。兩點。體育館。」只有 2.8 秒碎詞）短句聲調不穩、長句掉頻；使用者聽過 A/B 後選定 3.52 秒完整中性句 npc_boy ref"),
}


def main():
    refs = json.loads((HERE / "refs.json").read_text(encoding="utf-8"))
    ab = json.loads((HERE / "ab_refs.json").read_text(encoding="utf-8"))["arms"]
    anc_path = HERE.parent / "anchors" / "anchors.json"
    anc = json.loads(anc_path.read_text(encoding="utf-8"))
    for v, (arm, why) in CHOICE.items():
        a = ab[arm]
        if refs["voices"][v].get("chosen_arm") == arm:
            continue
        old = refs["voices"][v]
        shutil.copyfile(HERE / a["file"], HERE / "refs" / f"{v}.flac")
        take = Path(a["source"]).stem.replace("__", " ").split(" ")
        refs["voices"][v] = {"file": f"refs/{v}.flac", "sample_rate": a["sample_rate"], "duration_s": a["duration_s"], "ref_text": a["ref_text"], "shown_text": a["ref_text"], "source": f"{a['source'].split('/')[0].split('-')[1]} {Path(a['source']).stem}（{a['label']}；使用者 {DATE} 選定）",
                             "source_wav": a["source"], "source_wav_sha256": a.get("source_sha256"), "chosen_arm": arm, "replaced": {"source": old["source"], "ref_text": old["ref_text"], "date": DATE, "reason": why}}
        # 48 kbps 錨點 mp3（與舊錨點同規格：單聲道 24 kHz、LAME 48 kbps、單檔 < 200 KB）
        dst = HERE.parent / "anchors" / f"{v}.mp3"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(HERE / a["file"]), "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k", str(dst)], check=True)
        assert dst.stat().st_size < 200_000
        e = anc["anchors"][v]
        anc["anchors"][v] = {"anchor_source": f"{a['source'].split('/')[0].split('-')[1]} {Path(a['source']).stem}（{a['label']}，使用者 {DATE} 選定）", "changed": f"{DATE}：使用者聽過複製模式 A/B 後更換參考句。原：{e['anchor_source']}。原因：{why}",
                             "wavlm_calibration": None, "note": "舊設計模式的 WavLM 校準統計（n_known_good／min／median／anchor_sim_min）對新錨點無效，已清除；複製模式的說話人守門改用 CAM++（clone/voices_clone.json 的 anchor_sim_min）。"}
    refs["_note"] = refs["_note"].split(" 第二階段")[0] + f" {DATE}：使用者聽過 A/B 後，mirai_A 改用 mirai_1 r1t2、npc_boy_A 改用 npc_boy ref（replaced 欄位記錄原錨點）；其餘 6 個聲音維持現行錨點。"
    (HERE / "refs.json").write_text(json.dumps(refs, ensure_ascii=False, indent=1), encoding="utf-8")
    anc["_note"] = anc["_note"] + f" {DATE}：mirai_A、npc_boy_A 的錨點更換（見各自的 changed 欄位）；這兩個聲音的 WavLM 統計已清除。"
    anc_path.write_text(json.dumps(anc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ok", {v: refs["voices"][v]["source"] for v in CHOICE})


if __name__ == "__main__":
    main()

"""produce.py 的本機乾跑測試（不需 GPU）：python3 tests_produce.py
把 produce.py 裡的 /content 換成暫存資料夾，PRODUCE_DRYRUN=1 只建立 items（798 句）並檢查：
  * 聲音對應、F0 區間（天文社社長 [125,310]、籃球社隊長 [110,225]、晴 [200,335]、翔 [95,255]）、pins 不生成、必須出現的詞（學姊）、
  * 送進 TTS 的文字（姊→姐、哎呀！、dot／點）、哎呀句的情緒指令（沒有 inner_pause）、r5_ids.json 的每個 id 都存在。
"""
import json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "r3"))
from r3_common import prep_text  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
R3 = os.path.join(HERE, "..", "r3")
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
td = tempfile.mkdtemp()
content = os.path.join(td, "content")
os.makedirs(content)
for src in (R3 + "/r3_common.py", R3 + "/voices_r3.json", R3 + "/asr_equiv.json", HERE + "/emotion.py", HERE + "/emotion_map.json", HERE + "/speaker_map.json", HERE + "/pins.json"):
    shutil.copy(src, content)
shutil.copy(os.path.join(REPO, "scripts/audio/voice-lines.json"), os.path.join(content, "voice-lines.json"))
open(os.path.join(td, "produce.py"), "w", encoding="utf-8").write(open(HERE + "/produce.py", encoding="utf-8").read().replace('"/content', f'"{content}'))
bad = 0


def check(cond, msg):
    global bad
    if not cond:
        bad += 1
        print("FAIL", msg)


def dry(ids=None, extra_env=None):
    out = os.path.join(td, "out" + str(len(os.listdir(td))))
    for f in ("ids.json",):
        p = os.path.join(content, f)
        if os.path.exists(p):
            os.remove(p)
    if ids is not None:
        json.dump(ids, open(os.path.join(content, "ids.json"), "w"))
    env = dict(os.environ, PRODUCE_DRYRUN="1", PRODUCE_OUT=out, **(extra_env or {}))
    r = subprocess.run([sys.executable, os.path.join(td, "produce.py")], env=env, capture_output=True, text=True, cwd=td)
    assert r.returncode == 0, r.stderr[-800:]
    return json.load(open(os.path.join(out, "dryrun_items.json"))), r.stdout


items, out = dry()
pins = {k for k in json.load(open(HERE + "/pins.json")) if not k.startswith("_")}
ids = {i["id"] for i in items}
check(len(items) == 798 - len(pins) and not (ids & pins), f"pins 不生成：{len(items)} 句、交集 {ids & pins}")
by = {i["id"]: i for i in items}
lines = {f"{l['sceneId']}/{l['key']}": l for l in json.load(open(os.path.join(REPO, "scripts/audio/voice-lines.json")))["lines"]}
check(len(lines) == 798, "劇本 798 句")
# 學姊：送進 TTS 是「學姐」，必須出現的詞含「學姊」
for lid in ("end-blackhat/d26e92f9e606", "end-hare/6b99d348ea91", "end-true/d3e07ca47215", "prologue/067246d77a82"):
    check("姐" in by[lid]["text_tts"] and "姊" not in by[lid]["text_tts"] and "學姊" in by[lid]["must"], f"{lid} 姊→姐／must：{by[lid]['text_tts']} {by[lid]['must']}")
# 哎呀：送「哎呀！」，沒有 inner_pause
hey = [i for i in items if lines[i["id"]]["voiceText"].lstrip("…—「『 ").startswith("哎呀")]
hey_all = [i for i, l in lines.items() if l["voiceText"].lstrip("…—「『 ").startswith("哎呀")]
check(len(hey_all) == 7 and len(hey) == len([i for i in hey_all if i not in pins]), f"哎呀 7 句（其中已 pin 的不生成）：{len(hey)}／{len(hey_all)}")
for it in hey:
    check(it["text_tts"].startswith("哎呀！"), f"哎呀！：{it['text_tts']}")
    check("hey" in it["emotion_trace"]["mods"] and "inner_pause" not in it["emotion_trace"]["mods"], f"hey 不加 inner_pause：{it['emotion_trace']}")
    check("開頭「哎呀」輕快驚喜、語氣上揚明快。" in it["emotion_instruct"], it["emotion_instruct"])
# 檔名網域
for lid, key in (("sq-m2/56a1ad0d4bd4", "robots"), ("sq-m3/bdaf9a2a3b4e", "llms"), ("sq-m2/a9d296b196c6", "googlebot")):
    check(" 点 " in by[lid]["text_tts"] and " dot " not in by[lid]["text_tts"], f"預設念「點」（r5 小驗證：ASR 辨識得出「點」3/3、「dot」只有 1/3）：{by[lid]['text_tts']}")
sub, _ = dry(["sq-m2/56a1ad0d4bd4@dot", "sq-m2/56a1ad0d4bd4@dian", "sq-m2/56a1ad0d4bd4"])
sb = {i["id"]: i for i in sub}
check("robots dot txt" in sb["sq-m2/56a1ad0d4bd4@dot"]["text_tts"] and "robots 点 txt" in sb["sq-m2/56a1ad0d4bd4@dian"]["text_tts"], [i["text_tts"] for i in sub])
# r5_ids.json 的每個 id 都存在
r5 = json.load(open(HERE + "/r5_ids.json"))
check(all(i.split("@")[0] in lines for i in r5) and len(r5) == 22, "r5_ids.json")
sub, _ = dry(r5)
check(len(sub) == len([i for i in r5 if i.split("@")[0] not in pins]), f"r5 乾跑 {len(sub)} 句（22 句扣掉已 pin 的）")
# 翔 lowvoice 為正式描述
cfg = json.load(open(R3 + "/voices_r3.json", encoding="utf-8"))
V = {v["id"]: v for v in cfg["voices"]}
check("偏低沉" in V["kuro_A"]["design"] and V["kuro_A"]["f0"] == [95, 255], "翔 kuro_A 正式採用 lowvoice 描述、F0 [95,255]")
# per-NPC F0 覆寫要真的傳進 gate（produce.py 用 gate_voice）
src = open(HERE + "/produce.py", encoding="utf-8").read()
check('it["gate_voice"]' in src and 'v["f0"] = ent["f0"]' in src, "gate_voice／f0 覆寫")
smap = json.load(open(HERE + "/speaker_map.json", encoding="utf-8"))
check(smap["npcs"]["天文社社長"]["f0"] == [125, 310] and "f0" not in smap["npcs"]["籃球社隊長"] and V["npc_boy_A"]["f0"] == [110, 225] and V["hare_D"]["f0"] == [200, 335], "F0 設定")
# 第六輪：縮寫逐字母展開（voices_r3.json 的 acronym_style）、連續驚嘆號、句首殘留標點、www
check(cfg["acronym_style"] in ("space", "comma"), "acronym_style")
for lid in ("festival/87befd36491a", "prologue/b4366dd1deb6", "w4/5a2482e27e35", "sq-r1/17971bceba30", "end-blackhat/9cf492ef3e9d", "end-rin/2a08cbccb4d2", "sq-r3/3a19c7c2b32c"):
    t = by[lid]["text_tts"] if lid in by else prep_text(lines[lid]["voiceText"], cfg["dot_style"], cfg["acronym_style"], cfg.get("lead_acronym_style"))  # 第六輪套用後，這幾句是 pin（produce.py 不生成）→ 直接用 prep_text 算出「重跑時會送進 TTS 的文字」
    exp = {"festival/87befd36491a": "S-E-O 评审", "prologue/b4366dd1deb6": "A、E、O，是", "w4/5a2482e27e35": "L、C、P；", "sq-r1/17971bceba30": "W、W、W。", "end-blackhat/9cf492ef3e9d": "不行！快把", "end-rin/2a08cbccb4d2": "笨蛋。", "sq-r3/3a19c7c2b32c": "这，这是巡逻"}[lid]
    check(exp in t and (lid != "end-rin/2a08cbccb4d2" or t.startswith("笨蛋")) and (lid != "sq-r3/3a19c7c2b32c" or t.startswith("这，这")), f"{lid} 送進 TTS：{t}")
check("AI 灌出" in by["end-blackhat/c7d6f2113e6f"]["text_tts"] and "JSON-LD" in by["sq-m1/c120de437233"]["text_tts"] and "J、S" not in by["sq-m1/c120de437233"]["text_tts"], "AI／JSON-LD 不展開（常見詞，展開後反而不自然）")
check("F、A、Q" in by["festival/de5778e57ece"]["text_tts"], "FAQ 展開")
# 第七輪：句首的 SEO 寫成 S-E-O，並加「ASR 開頭必須是 SEO」的守門（voices_r3.json 的 lead_acronym_style）
check(cfg["lead_acronym_style"] == "dash", "lead_acronym_style = dash")
seo_lead = [i for i, l in lines.items() if l["voiceText"].lstrip("「『 ").startswith("SEO") and not l["voiceText"].lstrip("「『 ").startswith("SEO、")]
check({i["id"] for i in items if i["head_token"]} == {i for i in seo_lead if i in by}, f"head_token 只在句首是 SEO 的句子：{sorted(i['id'] for i in items if i['head_token'])}")
# festival 三句第七輪已套用成 pin（produce.py 不生成）→ 直接用 prep_text 算出「重跑時會送進 TTS 的文字」；不在 pin 時才檢查 head_token
for i in ("festival/87befd36491a", "festival/a100a77df946", "festival/af3037071ad0"):
    check(prep_text(lines[i]["voiceText"], cfg["dot_style"], cfg["acronym_style"], cfg["lead_acronym_style"]).startswith("S-E-O ") and (i in pins or by[i]["head_token"] == "SEO"), f"{i} 句首 SEO：S-E-O 開頭（pin 時不生成）")
check(all(i["head_token"] is None for i in items if i["id"] not in seo_lead), "其他句子沒有 head_token")
check(by["w4/82634510a82b"]["head_token"] is None and "S、E、O" in by["w4/82634510a82b"]["text_tts"], "句中的 SEO 維持 S、E、O、沒有開頭守門") if "w4/82634510a82b" in by else None
print("OK" if not bad else f"{bad} 個失敗")
shutil.rmtree(td, ignore_errors=True)
sys.exit(1 if bad else 0)

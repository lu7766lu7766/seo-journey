"""在 Colab VM 上跑的臉部 inpainting（animagine-xl-4.0 + 選配 IP-Adapter Plus）。
讀 /content/art_work/tasks.json，輸出 /content/art_out/<name>.png 與 meta.json。已存在的輸出會略過，所以中斷後重跑即可續做。
模型皆為公開模型，不需要任何 token。"""
import json
import os
import tarfile
import time

import torch
from diffusers import AutoPipelineForInpainting, EulerAncestralDiscreteScheduler
from PIL import Image

WORK = "/content/art_work"
PREP = f"{WORK}/prep"
OUT = "/content/art_out"
os.makedirs(OUT, exist_ok=True)

tasks = json.load(open(f"{WORK}/tasks.json"))
props = torch.cuda.get_device_properties(0)
vram = props.total_memory / 1024 ** 3
print(f"GPU: {props.name} {vram:.1f} GB", flush=True)
t0 = time.time()
pipe = AutoPipelineForInpainting.from_pretrained("cagliostrolab/animagine-xl-4.0", torch_dtype=torch.float16, use_safetensors=True)
pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(pipe.scheduler.config)
pipe = pipe.to("cuda")
if vram < 18:
    pipe.enable_vae_slicing()
    pipe.enable_attention_slicing()
need_ip = any(t.get("ip") for t in tasks)
if need_ip:
    pipe.load_ip_adapter("h94/IP-Adapter", subfolder="sdxl_models",
                         weight_name="ip-adapter-plus_sdxl_vit-h.safetensors", image_encoder_folder="models/image_encoder")
pipe.set_progress_bar_config(disable=True)
print(f"loaded in {time.time() - t0:.1f}s", flush=True)


def check_tokens(label, text):
    n = max(len(pipe.tokenizer(text).input_ids), len(pipe.tokenizer_2(text).input_ids))
    print(f"  tokens [{n:2d}/77] {label}", flush=True)
    if n > 77:
        raise ValueError(f"prompt too long ({n}) for {label}: {text}")


for t in tasks:
    check_tokens(t["name"] + " POS", t["prompt"])
    check_tokens(t["name"] + " NEG", t["neg"])

cache = {}


def load(path, mode):
    if path not in cache:
        cache[path] = Image.open(path).convert(mode)
    return cache[path]


meta = []
t_start = time.time()
for i, t in enumerate(tasks, 1):
    out_png = f"{OUT}/{t['name']}.png"
    meta.append(t)
    if os.path.exists(out_png):
        print(f"[{i}/{len(tasks)}] skip {t['name']}", flush=True)
        continue
    kw = {}
    if t.get("ip"):
        pipe.set_ip_adapter_scale(t.get("ip_scale", 0.4))
        kw["ip_adapter_image"] = load(f"{PREP}/{t['ip']}_crop1024.png", "RGB")
    elif need_ip:
        pipe.set_ip_adapter_scale(0.0)
        kw["ip_adapter_image"] = load(f"{PREP}/{t['init']}_crop1024.png", "RGB")
    img = pipe(
        prompt=t["prompt"], negative_prompt=t["neg"],
        image=load(f"{PREP}/{t['init']}_crop1024.png", "RGB"),
        mask_image=load(f"{PREP}/{t['mask']}_mask1024.png", "L"),
        strength=t["strength"], guidance_scale=t.get("guidance", 6.6),
        num_inference_steps=t.get("steps", 30),
        generator=torch.Generator(device="cuda").manual_seed(t["seed"]), **kw,
    ).images[0]
    img.save(out_png)
    print(f"[{i}/{len(tasks)}] {t['name']} ({time.time() - t_start:.0f}s)", flush=True)

json.dump(meta, open(f"{OUT}/meta.json", "w"), ensure_ascii=False, indent=1)
with tarfile.open("/content/art_out.tar.gz", "w:gz") as tf:
    tf.add(OUT, arcname="art_out")
print(f"ALL DONE {len(tasks)} in {time.time() - t_start:.0f}s", flush=True)

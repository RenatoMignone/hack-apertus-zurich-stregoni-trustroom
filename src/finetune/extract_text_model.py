"""Extract the text decoder of Apertus v1.5 8B (Apertus1p5ForConditionalGeneration) into a plain
ApertusForCausalLM checkpoint (model_type "apertus"), so that peft/trl train it text-only and
vLLM serves it natively (vLLM 0.34 has ApertusForCausalLM with LoRA, but no Apertus1p5).
The v1.5 text decoder is ApertusForCausalLM (modular_apertus1p5 subclasses it); only the input
embedding is wider (266'752 rows incl. image/audio tokens) than the LM head (131'072). Text tokens
are all < 131'072, so the embedding is cut to the LM-head width.
Usage: python extract_text_model.py SRC DST
"""
import json, os, shutil, sys
from safetensors import safe_open
from safetensors.torch import save_file

src, dst = sys.argv[1], sys.argv[2]
os.makedirs(dst, exist_ok=True)
cfg = json.load(open(f"{src}/config.json"))
tc = dict(cfg["text_config"])
V = tc["output_vocab_size"]
tc.update(model_type="apertus", architectures=["ApertusForCausalLM"], vocab_size=V, torch_dtype="bfloat16")
tc.pop("output_vocab_size", None)
json.dump(tc, open(f"{dst}/config.json", "w"), indent=2)
idx = json.load(open(f"{src}/model.safetensors.index.json"))["weight_map"]
shards = {}
for k, f in idx.items():
    if k == "lm_head.weight": nk = k
    elif k.startswith("model.language_model."): nk = "model." + k[len("model.language_model."):]
    else: continue
    shards.setdefault(f, []).append((k, nk))
wm, n = {}, 0
for f, keys in sorted(shards.items()):
    out = {}
    with safe_open(f"{src}/{f}", "pt") as s:
        for k, nk in keys:
            t = s.get_tensor(k)
            if nk == "model.embed_tokens.weight": t = t[:V].contiguous()
            out[nk] = t
    n += 1; name = f"model-{n:05d}.safetensors"
    save_file(out, f"{dst}/{name}", metadata={"format": "pt"})
    wm.update({k: name for k in out})
    print(name, len(out), flush=True)
json.dump({"metadata": {}, "weight_map": wm}, open(f"{dst}/model.safetensors.index.json", "w"), indent=1)
for x in ["tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "chat_template.jinja", "generation_config.json", "LICENSE.txt"]:
    if os.path.exists(f"{src}/{x}"): shutil.copy(f"{src}/{x}", dst)
print("ok", len(wm), "tensors")

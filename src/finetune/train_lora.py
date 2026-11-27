"""LoRA fine-tuning of the Apertus v1.5 8B text decoder (extracted with extract_text_model.py) on the TrustRoom
planning data. Loss only on assistant tokens (tool calls + final answers); tool outputs and prompts are masked.
Run on the Blackwell through gpu-batch (suspended automatically while dictations/Franca are active):
  gpu-batch trustroom-lora -- /opt/blackwell/venv-hack/bin/python train_lora.py --data train.jsonl --out /srv/modelli/adapters/...
"""
import argparse, json, math, os, random, time
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import LoraConfig, get_peft_model

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="/srv/modelli/apertus-v1.5-8b-text")
ap.add_argument("--data", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--epochs", type=float, default=1.0); ap.add_argument("--lr", type=float, default=2e-4)
ap.add_argument("--accum", type=int, default=16); ap.add_argument("--max_len", type=int, default=2048)
ap.add_argument("--rank", type=int, default=16); ap.add_argument("--max_vram_gb", type=float, default=29.0)
args = ap.parse_args()
torch.set_num_threads(8)
total = torch.cuda.get_device_properties(0).total_memory
torch.cuda.set_per_process_memory_fraction(min(1.0, args.max_vram_gb * 2**30 / total))

tok = AutoTokenizer.from_pretrained(args.model)
A_START, A_END, T_START, T_END = (tok.convert_tokens_to_ids(t) for t in ("<|assistant_start|>", "<|assistant_end|>", "<|tool_output_start|>", "<|tool_output_end|>"))

def encode(ex):
    for m in ex["messages"]:  # arguments as JSON strings: the template rejects empty dicts ({} is falsy in jinja)
        for c in m.get("tool_calls") or []:
            if not isinstance(c["function"]["arguments"], str): c["function"]["arguments"] = json.dumps(c["function"]["arguments"], ensure_ascii=False)
    text = tok.apply_chat_template(ex["messages"], tools=ex.get("tools"), tokenize=False)
    ids = tok(text, add_special_tokens=False)["input_ids"]
    labels, in_a, in_t = [], False, False
    for i in ids:
        if i == A_START: in_a = True; labels.append(-100); continue
        if i == T_START: in_t = True; labels.append(-100); continue
        if i == T_END: in_t = False; labels.append(-100); continue
        labels.append(i if in_a and not in_t else -100)
        if i == A_END: in_a = False
    return ids, labels

data = [json.loads(l) for l in open(args.data)]
enc, skipped = [], 0
for ex in data:
    ids, lab = encode(ex)
    if len(ids) > args.max_len: skipped += 1; continue
    enc.append((ids, lab))
print(f"examples {len(enc)} skipped(>{args.max_len}) {skipped} mean_len {sum(len(i) for i, _ in enc) / len(enc):.0f}", flush=True)
print("sample:", tok.decode(enc[0][0])[-600:], flush=True)
print("trained part:", tok.decode([t for t in enc[0][1] if t != -100]), flush=True)

model = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.bfloat16, attn_implementation="sdpa").cuda()
model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
model.config.use_cache = False
model.enable_input_require_grads()
cfg = LoraConfig(r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0.05, task_type="CAUSAL_LM",
                 target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "up_proj", "down_proj"])
model = get_peft_model(model, cfg); model.print_trainable_parameters()
params = [p for p in model.parameters() if p.requires_grad]
opt = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0, betas=(0.9, 0.99))
steps = math.ceil(len(enc) * args.epochs / args.accum); warm = max(5, steps // 20)
sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1, (s + 1) / warm) * 0.5 * (1 + math.cos(math.pi * min(1, s / steps))))
rng = random.Random(0); order = []
while len(order) < steps * args.accum: o = list(range(len(enc))); rng.shuffle(o); order += o
order = order[:steps * args.accum]
model.train(); t0 = time.time(); run = 0.0; log = open(os.path.join(args.out, "train_log.jsonl"), "w")
for step in range(steps):
    tot_tok = sum(sum(1 for x in enc[j][1] if x != -100) for j in order[step * args.accum:(step + 1) * args.accum])
    loss_sum = 0.0
    for j in order[step * args.accum:(step + 1) * args.accum]:
        ids, lab = enc[j]
        x = torch.tensor([ids], device="cuda"); y = torch.tensor([lab], device="cuda")
        logits = model(input_ids=x).logits[:, :-1].float()
        loss = torch.nn.functional.cross_entropy(logits.reshape(-1, logits.size(-1)), y[:, 1:].reshape(-1), ignore_index=-100, reduction="sum") / tot_tok
        loss.backward(); loss_sum += loss.item()
        del logits, loss
    torch.nn.utils.clip_grad_norm_(params, 1.0); opt.step(); sched.step(); opt.zero_grad(set_to_none=True)
    run = loss_sum if step == 0 else 0.9 * run + 0.1 * loss_sum
    rec = {"step": step + 1, "of": steps, "loss": round(loss_sum, 4), "ema": round(run, 4), "lr": sched.get_last_lr()[0],
           "min": round((time.time() - t0) / 60, 1), "peak_gb": round(torch.cuda.max_memory_allocated() / 2**30, 1)}
    log.write(json.dumps(rec) + "\n"); log.flush()
    if step % 5 == 0 or step == steps - 1: print(rec, flush=True)
    if (step + 1) % 100 == 0: model.save_pretrained(os.path.join(args.out, f"ckpt-{step + 1}"))
model.save_pretrained(args.out); tok.save_pretrained(args.out)
print("saved", args.out, "minutes", round((time.time() - t0) / 60, 1), "peak_gb", round(torch.cuda.max_memory_allocated() / 2**30, 1))

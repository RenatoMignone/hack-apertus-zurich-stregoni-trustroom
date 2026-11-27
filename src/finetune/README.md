# Apertus adapter

This folder contains the optional TrustRoom LoRA workflow. The application invokes the configured OpenAI-compatible endpoint through [its model client](../trustroom/assistant/model.py).

- `gen_dataset.py` and `fix_lang.py` prepare the training examples using the tool contract in `tools.json` and the helpers in `trustroom_lib.py`.
- `train_lora.py` trains the adapter. `extract_text_model.py` prepares the text-only base used by the serving setup.
- `serve_trustroom.sh` serves both `apertus-8b-base` and the `trustroom` adapter through vLLM. The script documents its GPU host and local port setup.
- `data/eval.json` is the held-out set for the [model comparison](../eval/model_comparison/). Keep generated training files and weights local.

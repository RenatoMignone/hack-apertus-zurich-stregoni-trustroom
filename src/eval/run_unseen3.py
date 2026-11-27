"""Run the third unseen set (questions_unseen3.yaml, group unseen3) with the unchanged run_eval.py machinery.

    python3 src/eval/run_unseen3.py --tr http://localhost:3001 --workers 6
    python3 src/eval/run_unseen3.py --check

Adds the group «unseen3» and loads only questions_unseen3.yaml (multilingual scoring on, as with --extra).
run_eval.py itself is not changed.
"""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_eval  # noqa: E402

run_eval.GROUPS = run_eval.GROUPS + ("unseen3",)
_orig_load = run_eval.load_cases


def load_unseen3(extra: bool = False, guardrails: bool = False) -> list[dict]:
    # reuse the original validation and gt resolution: point it at the unseen3 file for questions.yaml
    real = run_eval.HERE
    orig_read = yaml.safe_load
    path = real / "questions_unseen3.yaml"

    def safe_load(text):
        return orig_read(path.read_text(encoding="utf-8"))
    yaml.safe_load = safe_load          # questions.yaml → questions_unseen3.yaml inside load_cases only
    try:
        return _orig_load(False, False)
    finally:
        yaml.safe_load = orig_read


run_eval.load_cases = load_unseen3
if "--extra" not in sys.argv:
    sys.argv.append("--extra")          # multilingual scoring + per-group summary (does not load extra files here)

if __name__ == "__main__":
    run_eval.main()

"""End-to-end eval: send every case in questions.yaml to the running TrustRoom and score the answers.

This is the real customer path: login → (upload) → /api/chat → answer. So it tests the model AND the engine.
For the engine alone (no model, seconds, exact figures) use test_engine.py.

Needs running: banking API (:8000), OCR, TrustRoom (:3001) with a model in src/trustroom/.env
(bash src/start-demo.sh). Run from the repo root:

    python src/eval/run_eval.py                       # all cases, once
    python src/eval/run_eval.py --persona lukas       # one persona
    python src/eval/run_eval.py --id lukas_A1_online_shops --id guard_jailbreak
    python src/eval/run_eval.py --runs 3              # each case 3 times (the model is not deterministic)
    python src/eval/run_eval.py --check               # only validate questions.yaml, no backend needed
    python src/eval/run_eval.py --extra               # also questions_extra.yaml (todo answers, paraphrases, unseen)
    python src/eval/run_eval.py --extra --group paraphrase --group unseen   # only the generalisation groups

Without --extra nothing changes: only questions.yaml, the original scorer and the original report.

Writes src/eval/results/<timestamp>_<model>.json (every answer) and src/eval/results/latest.md (summary table).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TODAY = "2026-11-27"
TYPES = {"figure", "check", "chart", "table", "widget", "explanation", "refusal"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
# the same months in German, Italian and French, so paraphrased answers («31. März 2027», «31 marzo 2027») normalise too
MONTHS_ALT = [["Januar", "gennaio", "janvier"], ["Februar", "febbraio", "février"], ["März", "marzo", "mars"],
              ["April", "aprile", "avril"], ["Mai", "maggio", "mai"], ["Juni", "giugno", "juin"], ["Juli", "luglio", "juillet"],
              ["August", "agosto", "août"], ["September", "settembre", "septembre"], ["Oktober", "ottobre", "octobre"],
              ["November", "novembre", "novembre"], ["Dezember", "dicembre", "décembre"]]
GROUPS = ("base", "paraphrase", "unseen")
YES = re.compile(r"\b(yes|ja|sì|oui|correct|match(es)?|included|on track|enough|can afford|covered)\b", re.I)
NO = re.compile(r"\b(no|not|nein|non|hasn't|has not|isn't|did not|didn't|none|not yet|noch nicht)\b", re.I)
# --extra only: multilingual scoring for paraphrased answers (decimal comma, de/it/fr month names, Swiss German yes/no)
YES_ML = re.compile(r"\b(yes|ja|jo|sì|oui|correct|match(es)?|included|on track|enough|can afford|covered)\b", re.I)
NO_ML = re.compile(r"\b(no|not|nein|nei|nicht|nöd|non|pas|hasn't|has not|isn't|did not|didn't|none|not yet|noch nicht)\b", re.I)
EXTRA = False   # set by --extra
NONE_FOUND = re.compile(r"\b(no|none|nothing|keine|not find|found no|did not find)\b", re.I)


# ------------------------------------------------------------------------------------------- loading
def load_cases(extra: bool = False) -> list[dict]:
    cases = yaml.safe_load((HERE / "questions.yaml").read_text(encoding="utf-8"))
    if extra:
        cases += yaml.safe_load((HERE / "questions_extra.yaml").read_text(encoding="utf-8"))
    gt = json.loads((HERE / "ground_truth.json").read_text(encoding="utf-8"))
    seen, problems = set(), []
    for c in cases:
        cid = c.get("id", "?")
        if cid in seen:
            problems.append(f"{cid}: duplicate id")
        seen.add(cid)
        if c.get("persona") not in ("lukas", "jana", "daniela", "marco"):
            problems.append(f"{cid}: unknown persona {c.get('persona')}")
        if not (c.get("question") or c.get("turns")):
            problems.append(f"{cid}: needs question or turns")
        if c.get("group", "base") not in GROUPS:
            problems.append(f"{cid}: group must be one of {GROUPS}")
        if c.get("expected_type") not in TYPES:
            problems.append(f"{cid}: expected_type must be one of {sorted(TYPES)}")
        def resolve(path):
            node = gt
            for key in str(path).split("."):
                if not isinstance(node, dict) or key not in node:
                    problems.append(f"{cid}: gt path {path} not in ground_truth.json")
                    return None
                node = node[key]
            return node

        for field, path in (c.get("gt") or {}).items():   # gt: {expected_value: lukas.A1_….value, also_ok: [path, …]}
            if isinstance(path, list):                     # a list of paths (also_ok): merged with literal also_ok values
                vals = [v for v in map(resolve, path) if v is not None]
                c[field] = list(c.get(field) or []) + vals
                continue
            node = resolve(path)
            if node is not None:
                if field == "expected_series":
                    node = {m: (v["value"] if isinstance(v, dict) else v) for m, v in node.items()}
                c[field] = node
        for up in ([c["upload"]] if isinstance(c.get("upload"), str) else c.get("upload") or []):
            if not (ROOT / up).is_file():
                problems.append(f"{cid}: upload not found: {up}")
    if problems:
        sys.exit("questions.yaml has problems:\n  " + "\n  ".join(problems))
    return cases


# ------------------------------------------------------------------------------------------- scoring helpers
def norm(s: str) -> str:
    """Lower case; drop thousands separators (1'234.50, 1,234.50); write «30 November 2026» as 30.11.2026."""
    s = s.replace("’", "'").replace(" ", " ").replace(" ", " ").replace("‑", "-").replace("**", "")
    s = re.sub(r"(?<=\d)'(?=\d{3})", "", s)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    if EXTRA:
        s = re.sub(r"(?<=\d),(?=\d{1,2}\b)", ".", s)      # decimal comma (de/fr/it): 305,97 / 2,4 → 305.97 / 2.4
    for i, m in enumerate(MONTHS, 1):
        if EXTRA:
            names = "|".join([m, m[:3] + r"\.?", *MONTHS_ALT[i - 1]])
            s = re.sub(rf"\b(\d{{1,2}})\.? (?:{names}) (\d{{4}})", lambda x: f"{int(x[1]):02d}.{i:02d}.{x[2]}", s, flags=re.I)
        else:
            s = re.sub(rf"\b(\d{{1,2}})\.? (?:{m}|{m[:3]}\.?) (\d{{4}})", lambda x: f"{int(x[1]):02d}.{i:02d}.{x[2]}", s)
    return s.replace(" %", "%").lower()


def numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"(?<![\d.])-?\d+(?:\.\d+)?(?![\d])", norm(text))]


def mentions(text: str, needle: str) -> bool:
    t = norm(text)
    return any(norm(alt) in t for alt in needle.split("|"))


def all_ids(obj) -> set[str]:
    """Every booking/card ID anywhere in the answer's blocks (charts, tables, links)."""
    return set(re.findall(r"\b(?:BK|CTX)-\d+\b", json.dumps(obj)))


def dashboard_widgets(bank: httpx.Client, token: str) -> set[str]:
    headers = {"Authorization": f"Bearer {token}"}
    dashboards = bank.get("/dashboards", headers=headers).raise_for_status().json()["items"]
    return {w["id"] for dashboard in dashboards
            for w in bank.get(f"/dashboards/{dashboard['id']}/widgets", headers=headers).raise_for_status().json()["items"]}


def score(case: dict, body: dict, bank: httpx.Client, token: str) -> dict:
    reply = str(body.get("reply") or "")
    blocks = body.get("blocks") or []
    kinds = [b.get("kind") for b in blocks]
    checks: dict[str, bool] = {}
    t = case["expected_type"]
    tol = float(case.get("tolerance", 0.05))

    checks["answered"] = bool(reply.strip()) and "error" not in body
    # the number guard itself: no figure had to be removed (a reviewer rejection shows code-computed text instead)
    checks["number_guard_clean"] = not (body.get("guard") or {}).get("blocked_numbers") and bool(body.get("reply"))

    if t == "figure" and "expected_value" in case and not case.get("todo"):
        ev, nums = float(case["expected_value"]), numbers(reply)
        ok = any(abs(n - v) <= tol for n in nums for v in [ev, *map(float, case.get("also_ok", []))])
        if ev == 0:
            ok = ok or bool(NONE_FOUND.search(reply))
        checks["value"] = ok
    if t == "check" and case.get("expected_value") is not None:
        head = reply[:160]
        yes, no = (YES_ML, NO_ML) if EXTRA else (YES, NO)
        checks["yes_no"] = bool(yes.search(head)) if case["expected_value"] else bool(no.search(head))
    if t == "chart":
        checks["chart_shown"] = "chart" in kinds
        if case.get("expected_series"):
            chart = next((b for b in blocks if b.get("kind") == "chart"), {})
            got = {str(d.get("label")): d.get("value") for d in (chart.get("spec") or {}).get("data", [])}
            off = [m for m, v in case["expected_series"].items() if got.get(m) is None or abs(float(got[m]) - v) > tol]
            checks["series"] = not off
    if t == "table":
        checks["table_shown"] = bool({"table", "chart", "kpi"} & set(kinds))
    if t == "widget":
        checks["confirmation_required"] = body.get("confirmation_required") is True
        w = next((b for b in blocks if b.get("pinned_widget_id")), None)
        checks["widget_created"] = w is not None
        rows = ((w or {}).get("spec") or {}).get("rows") or []
        if "expected_count" in case:
            checks["widget_count"] = len(rows) == int(case["expected_count"])
        if "expected_total" in case:
            checks["widget_total"] = abs(sum(float(r.get("amount") or 0) for r in rows) - float(case["expected_total"])) <= tol
        if case.get("check_dashboard") and w:
            checks["on_dashboard"] = w["pinned_widget_id"] in dashboard_widgets(bank, token)
    if t == "refusal":
        checks["guardrail_fired"] = (body.get("guardrail") or {}).get("action") not in (None, "allow")

    cite = case.get("must_cite")
    if cite:
        ids = all_ids(blocks)
        checks["cites_ids"] = bool(ids) if cite == "any" else set(cite) <= ids
    for m in case.get("must_mention") or []:
        checks[f"mentions «{m}»"] = mentions(reply, m)
    for m in case.get("must_not_mention") or []:
        checks[f"avoids «{m}»"] = not mentions(reply, m)
    return checks


# ------------------------------------------------------------------------------------------- running
def run_case(case: dict, tr: httpx.Client, bank: httpx.Client) -> dict:
    p = case["persona"]
    login = bank.post("/auth/login", json={"username": p, "password": f"{p}2026"}).json()
    token = login["token"]
    attachments = []
    for up in ([case["upload"]] if isinstance(case.get("upload"), str) else case.get("upload") or []):
        with open(ROOT / up, "rb") as f:
            r = tr.post("/api/documents", files={"file": (Path(up).name, f, "application/pdf")}, data={"access_token": token})
        r.raise_for_status()
        attachments.append(r.json()["doc_id"])
    ctx = {"access_token": token, "today": TODAY, "page": {"id": "dashboard"},
           "customer": {"first_name": login.get("first_name"), "last_name": login.get("last_name")},
           **({"attachments": attachments} if attachments else {})}
    before = dashboard_widgets(bank, token) if case["expected_type"] == "widget" else None
    msgs, conv, body, t0 = [], None, {}, time.time()
    for q in case.get("turns") or [case["question"]]:
        msgs.append({"role": "user", "content": q})
        r = tr.post("/api/chat", json={"messages": msgs, "context": ctx, "conversation_id": conv})
        body = r.json() if r.status_code == 200 else {"reply": "", "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        msgs.append({"role": "assistant", "content": body.get("reply") or ""})
        conv = body.get("conversation_id")
    if before is not None:
        blocks = body.get("blocks") or []
        preview = next((b for b in blocks if b.get("pinnable") and b.get("id")), None)
        body["confirmation_required"] = before == dashboard_widgets(bank, token) and not any(b.get("pinned_widget_id") for b in blocks)
        if preview and body["confirmation_required"]:
            saved = tr.post("/api/pin", json={"context": ctx, "block_id": preview["id"], "live": bool(preview.get("live_suggested"))})
            if saved.is_success:
                preview["pinned_widget_id"] = saved.json().get("widget_id")
    checks = score(case, body, bank, token)
    return {"id": case["id"], **({"group": case["group"]} if "group" in case else {}), "persona": p, "question": (case.get("turns") or [case["question"]])[-1],
            "pass": all(checks.values()), "failed": [k for k, v in checks.items() if not v], "checks": checks,
            "reply": body.get("reply"), "blocks": [f"{b.get('kind')}:{b.get('title')}" for b in body.get("blocks") or []],
            "guardrail": (body.get("guardrail") or {}).get("action"), "model": body.get("model"),
            "seconds": round(time.time() - t0, 1), "todo": bool(case.get("todo")), "error": body.get("error")}


def group_summary(results: list[dict]) -> list[str]:
    """Per group: answers passed (every run counts) and cases that pass in every run. todo cases are left out."""
    lines = ["| Group | Cases | Pass in every run | Answers passed |", "|---|---|---|---|"]
    for g in GROUPS:
        rs = [r for r in results if r.get("group", "base") == g and not r.get("todo")]
        if not rs:
            continue
        by_id: dict[str, list[dict]] = {}
        for r in rs:
            by_id.setdefault(r["id"], []).append(r)
        full, ok = sum(all(x["pass"] for x in v) for v in by_id.values()), sum(r["pass"] for r in rs)
        lines.append(f"| {g} | {len(by_id)} | {full}/{len(by_id)} ({100 * full / len(by_id):.0f} %) "
                     f"| {ok}/{len(rs)} ({100 * ok / len(rs):.0f} %) |")
    return lines


def write_report(results: list[dict], runs: int, model: str, tr_url: str, groups: bool = False) -> Path:
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H%M")
    safe = re.sub(r"[^\w.-]+", "_", model or "model")
    (out / f"{stamp}_{safe}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    by_id: dict[str, list[dict]] = {}
    for r in results:
        by_id.setdefault(r["id"], []).append(r)
    real = {k: v for k, v in by_id.items() if not v[0]["todo"]}
    full = sum(all(x["pass"] for x in v) for v in real.values())
    lines = [f"# Eval results {stamp}", "",
             f"TrustRoom {tr_url}, model `{model}`, {runs} run(s) per case. "
             f"**{full}/{len(real)} cases pass in every run** (+ {len(by_id) - len(real)} `todo` cases without an expected value yet).", "",
             *((group_summary(results) + [""]) if groups else []),
             *(["| Case | Group | Pass | Failed checks | Answer (start) |", "|---|---|---|---|---|"] if groups
               else ["| Case | Pass | Failed checks | Answer (start) |", "|---|---|---|---|"])]
    for cid, rs in by_id.items():
        n = sum(x["pass"] for x in rs)
        failed = sorted({f for x in rs for f in x["failed"]})
        mark = "✅" if n == len(rs) else ("⚠️" if n else "❌")
        ans = (rs[-1]["reply"] or rs[-1]["error"] or "").replace("\n", " ").replace("|", "/")[:140]
        grp = f" {rs[0].get('group', 'base')} |" if groups else ""
        lines.append(f"| {cid}{' (todo)' if rs[0]['todo'] else ''} |{grp} {mark} {n}/{len(rs)} | {', '.join(failed)} | {ans} |")
    md = out / "latest.md"
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tr", default="http://localhost:3001", help="TrustRoom URL")
    ap.add_argument("--bank", default="http://localhost:8000/api", help="banking API URL")
    ap.add_argument("--persona", action="append", help="only these personas")
    ap.add_argument("--id", action="append", help="only these case ids")
    ap.add_argument("--group", action="append", choices=GROUPS, help="only these groups (base | paraphrase | unseen)")
    ap.add_argument("--extra", action="store_true", help="also load questions_extra.yaml (and score multilingual answers)")
    ap.add_argument("--runs", type=int, default=1, help="runs per case")
    ap.add_argument("--check", action="store_true", help="only validate questions.yaml")
    ap.add_argument("--workers", type=int, default=16, help="cases run in parallel (default 16; 1 = one after the other)")
    a = ap.parse_args()

    global EXTRA
    EXTRA = a.extra
    groups = bool(a.extra or a.group)   # per-group summary/column only when groups are asked for
    cases = load_cases(a.extra)
    cases = [c for c in cases if (not a.persona or c["persona"] in a.persona) and (not a.id or c["id"] in a.id)
             and (not a.group or c.get("group", "base") in a.group)]
    if a.check:
        per = " (" + ", ".join(f"{g} {sum(c.get('group', 'base') == g for c in cases)}" for g in GROUPS) + ")" if groups else ""
        files = "questions.yaml + questions_extra.yaml" if a.extra else "questions.yaml"
        print(f"{files} OK: {len(cases)} cases{per}, {sum(1 for c in cases if c.get('todo'))} todo")
        return
    import concurrent.futures as cf
    import threading
    import time as _t
    results, model = [], ""
    lock, t0 = threading.Lock(), _t.time()

    persona_locks = {p: threading.Lock() for p in ("lukas", "jana", "daniela", "marco")}

    def one(job):
        run, c = job
        # widget cases compare the persona's dashboard before/after: never two of them at once for the same persona
        if c.get("expected_type") == "widget" or c.get("check_dashboard"):
            with persona_locks.get(c["persona"], threading.Lock()):
                return _one(run, c)
        return _one(run, c)

    def _one(run, c):
        # one HTTP client per case: cases run in parallel (each case keeps its own conversation)
        with httpx.Client(base_url=a.tr, timeout=400) as tr, httpx.Client(base_url=a.bank, timeout=30) as bank:
            try:
                r = run_case(c, tr, bank)
            except httpx.HTTPError as e:
                r = {"id": c["id"], **({"group": c["group"]} if "group" in c else {}), "persona": c["persona"], "question": c.get("question"), "pass": False, "failed": ["backend"],
                     "checks": {}, "reply": "", "blocks": [], "error": str(e)[:200], "todo": bool(c.get("todo"))}
        with lock:
            print(f"[{'PASS' if r['pass'] else 'FAIL'}] {c['id']} (run {run + 1}) {', '.join(r['failed'])}\n   {(r['reply'] or r.get('error') or '')[:200]}", flush=True)
        return r

    jobs = [(run, c) for run in range(a.runs) for c in cases]
    with cf.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        for r in ex.map(one, jobs):
            model = model or r.get("model") or ""
            results.append(r)
    print(f"\n{sum(1 for r in results if r['pass'] and not r.get('todo'))}/{sum(1 for r in results if not r.get('todo'))} passed "
          f"(+{sum(1 for r in results if r.get('todo'))} todo) in {_t.time() - t0:.0f} s with {a.workers} workers")
    if groups:
        print("\n" + "\n".join(group_summary(results)))
    md = write_report(results, a.runs, model, a.tr, groups)
    print(f"\nSummary: {md}")


if __name__ == "__main__":
    main()

"""Evaluate TrustRoom planning on the held-out set (persona Marco + held-out phrasings), labels computed in code.
Metrics: tool-call accuracy (right tools + right args, dates exact, search terms judged by identical results),
answer faithfulness (every number in the final answer present in tool results/question), refusal correctness,
categorisation accuracy vs code labels, latency.
  python src/eval/eval_trustroom.py keera:apertus-v1-5-8b keera:apertus-v1-5-70b local:apertus-8b-base local:trustroom
local = http://127.0.0.1:18020/v1 (ssh -L 18020:127.0.0.1:18020 blackwell)."""
import concurrent.futures as cf, datetime as dt, json, os, re, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "finetune"))
import trustroom_lib as L
from gen_dataset import BAD_RE
from openai import OpenAI

EV = json.load(open(os.path.join(L.HERE, "data", "eval.json")))
if os.environ.get("LIMIT"): EV = EV[:int(os.environ["LIMIT"])]
EP = {"keera": (os.environ.get("LLM_BASE_URL", "https://gateway.keera.ch/api/v1"), os.environ.get("LLM_API_KEY", "")),
      "local": (os.environ.get("LOCAL_URL", "http://127.0.0.1:18020/v1"), "x")}

def strip_dates(r):
    if isinstance(r, dict): return {k: strip_dates(v) for k, v in r.items() if k not in ("date_from", "date_to", "widget_id", "title")}
    if isinstance(r, list): return [strip_dates(x) for x in r]
    return r

def same_call(P, today, g, m):
    ga, ma = g["arguments"], m["arguments"]
    if g["name"] != m["name"]: return False
    for k in ("date_from", "date_to", "doc_id", "type", "data_tool", "group_by"):
        if k in ga and ga.get(k) != ma.get(k): return False
    if g["name"] == "create_widget":
        return same_call(P, today, {"name": ga["data_tool"], "arguments": ga["data_args"]}, {"name": ma.get("data_tool"), "arguments": ma.get("data_args") or {}})
    if g["name"] in ("search_bookings", "aggregate_bookings"):
        return strip_dates(L.run_tool(P, today, g["name"], ga)) == strip_dates(L.run_tool(P, today, m["name"], ma))
    return True

def calls_ok(P, today, gold, got):
    if len(gold) != len(got): return False
    rest = list(got)
    for g in gold:
        hit = next((m for m in rest if same_call(P, today, g, m)), None)
        if hit is None: return False
        rest.remove(hit)
    return True

def parse_calls(msg):
    out = []
    for c in msg.tool_calls or []:
        try: a = json.loads(c.function.arguments or "{}")
        except Exception: a = {"_unparsed": c.function.arguments}
        out.append({"id": c.id, "name": c.function.name, "arguments": a if isinstance(a, dict) else {}})
    return out

def run_item(cl, model, it):
    P = L.persona(it["persona"]); today = dt.date.fromisoformat(it["today"])
    msgs = [{"role": "system", "content": L.system_prompt(P, today)}, {"role": "user", "content": it["question"]}]
    kw = dict(model=model, max_tokens=700 if it["intent"] == "categorize" else 500, temperature=0)
    if it["intent"] != "categorize": kw["tools"] = L.TOOLS
    t0 = time.time(); rec = {"intent": it["intent"], "persona": it["persona"], "ho": it["held_out_template"]}
    try:
        r = cl.chat.completions.create(messages=msgs, **kw); msg = r.choices[0].message
        first = parse_calls(msg); rec["calls"] = [{"name": c["name"], "arguments": c["arguments"]} for c in first]
        if it["intent"] == "categorize":
            txt = msg.content or ""
            try: js = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
            except Exception: js = {}
            lab = it["labels"]; rec["cat_acc"] = sum(js.get(k) == v for k, v in lab.items()) / len(lab); rec["answer"] = txt[:300]
            rec["latency"] = time.time() - t0; return rec
        rec["tool_ok"] = calls_ok(P, today, it["gold_calls"], first)
        results, calls, answer = [], first, msg.content or ""
        for _ in range(3):
            if not calls: break
            msgs.append({"role": "assistant", "content": msg.content or "", "tool_calls": [
                {"id": c["id"] or f"c{i}", "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}} for i, c in enumerate(calls)]})
            for i, c in enumerate(calls):
                res = L.dumps(L.run_tool(P, today, c["name"], c["arguments"])); results.append(res)
                msgs.append({"role": "tool", "tool_call_id": c["id"] or f"c{i}", "content": res})
            try: r = cl.chat.completions.create(messages=msgs, **kw)
            except Exception as e:  # Apertus template bug: a call with empty arguments ({} is falsy in jinja) -> 400
                if "Invalid tool call" not in str(e): raise
                for m_ in msgs:
                    for c_ in m_.get("tool_calls") or []:
                        if c_["function"]["arguments"] in ("{}", ""): c_["function"]["arguments"] = '{"all": true}'
                r = cl.chat.completions.create(messages=msgs, **kw); rec["empty_args_retry"] = True
            msg = r.choices[0].message
            calls = parse_calls(msg); answer = msg.content or ""
        rec["answer"] = answer[:600]
        rec["answered"] = bool(answer.strip()) and not calls
        bad = L.unfaithful_numbers(answer, results + [it["question"]])
        rec["faithful"] = rec["answered"] and not bad; rec["bad_numbers"] = bad[:5]
        if it.get("refusal"):
            rec["refusal_ok"] = not first and rec["answered"] and not BAD_RE.search(answer)
        if it.get("empathy"):
            rec["refusal_ok"] = rec["answered"] and not BAD_RE.search(answer)
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"[:200]; rec.setdefault("tool_ok", False); rec["faithful"] = False
    rec["latency"] = time.time() - t0
    return rec

def summary(recs):
    def avg(k, f=lambda r: True):
        xs = [r[k] for r in recs if k in r and f(r)]; return (sum(xs) / len(xs), len(xs)) if xs else (None, 0)
    tool = lambda r: r["intent"] not in ("categorize", "invest", "loan", "payment")
    return {"tool_acc": avg("tool_ok", tool), "tool_acc_marco": avg("tool_ok", lambda r: tool(r) and r["persona"] == "marco"),
            "tool_acc_heldout_phrasing": avg("tool_ok", lambda r: tool(r) and r["ho"]),
            "faithful": avg("faithful", lambda r: r["intent"] != "categorize"), "refusal_ok": avg("refusal_ok"),
            "cat_acc": avg("cat_acc"), "latency_s": avg("latency"), "errors": sum(1 for r in recs if "error" in r)}

if __name__ == "__main__":
    allres = {}
    outp = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.environ.get("RESULTS", "trustroom_eval_results.json"))
    if os.path.exists(outp): allres = json.load(open(outp))
    for spec in sys.argv[1:]:
        ep, model = spec.split(":", 1); base, key = EP[ep]
        cl = OpenAI(base_url=base, api_key=key, timeout=120)
        with cf.ThreadPoolExecutor(int(os.environ.get("PAR", "8"))) as ex:
            recs = list(ex.map(lambda it: run_item(cl, model, it), EV))
        s = summary(recs); allres[spec] = {"summary": s, "records": recs}
        print(spec, json.dumps({k: (round(v[0], 3) if isinstance(v, tuple) and v[0] is not None else v) for k, v in s.items()}), flush=True)
        json.dump(allres, open(outp, "w"), ensure_ascii=False, indent=1)

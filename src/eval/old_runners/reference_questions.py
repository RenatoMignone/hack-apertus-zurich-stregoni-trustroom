import json,os,urllib.request,time,concurrent.futures as cf
TR=os.environ.get("TR_URL","http://localhost:3001")
OUT=os.environ.get("OUT","/Users/nicholasbunger/hack-apertus/hack-apertus-zurich-stregoni-trustroom/src/eval/reference_questions_run.json")
COMMON=["How much did I spend at online shops last month?","Did I pay my rent in each of the last 3 months?","Show me my monthly spending over the last 6 months as a chart.","Create a widget listing payments due in the next 30 days."]
Q={"lukas":["What do I spend on going out compared to last year?","Which of my subscriptions got more expensive?","When is my car insurance due, and how much was it last year?","Will my reserves account cover next year's annual bills?","How much did our holiday in Italy cost in total?","Am I on track for my Japan trip?"],
"jana":["How has my spending changed since I started working?","What do I spend on eating out and going out per month?","How much do I still owe on instalments, and when are they paid off?","Build me a simple monthly budget based on my last three months.","How much should I put aside for taxes every month?","How long would my savings last if I lost my job?","Show me all subscriptions and recurring payments.","When will I have paid back my parents?"],
"daniela":["How much money do I have left until my next salary, after all fixed costs?","Has Lina's child support arrived this month? When did it come in the past months?","Which bills are due in the next two weeks?","Where could I save CHF 100 per month?","How often did I have to use my emergency fund this year?","Show me my fixed costs compared to my income as a simple chart."],
"marco":["How much mortgage interest did we pay in 2025? Can I deduct that in my tax return?","Show me the interest rate of my SARON mortgage over the last 3 years.","When does my next mortgage tranche mature, and what do I have to decide?","What would happen to our costs if SARON went up by 1 %?","How much do we spend on the house per year, including interest, amortisation and maintenance?","How much do we owe in total, including the car lease?","Is our house savings account enough for the next bigger repair?"]}
def post(u,d):
    r=urllib.request.Request(u,json.dumps(d).encode(),{"Content-Type":"application/json"})
    try: return json.load(urllib.request.urlopen(r,timeout=180))
    except urllib.error.HTTPError as e: return {"error":e.code,"detail":e.read().decode()[:200]}
def run(u,q):
    t=post("http://localhost:8000/api/auth/login",{"username":u,"password":u+"2026"})["token"]
    t0=time.time(); d=post(TR+"/api/chat",{"messages":[{"role":"user","content":q}],"context":{"access_token":t,"today":"2026-11-27","page":{"id":"trustroom"}}})
    return {"user":u,"q":q,"s":round(time.time()-t0,1),"reply":d.get("reply") or d,"blocks":[b["kind"]+":"+b["title"] for b in d.get("blocks",[])],"guard":d.get("guard")}
import sys
ONLY=sys.argv[1:]
jobs=[(u,q) for u in Q for q in COMMON]+[(u,q) for u,qs in Q.items() for q in qs]
jobs=[j for j in jobs if not ONLY or j[0] in ONLY]
with cf.ThreadPoolExecutor(4) as ex: res=list(ex.map(lambda x:run(*x),jobs))
json.dump(res,open(OUT,"w"),ensure_ascii=False,indent=1)
for r in res: print(f"[{r['user']}] {r['q']}\n  {r['s']}s guard={r['guard'] and r['guard']['ok']} blocks={r['blocks']}\n  -> {str(r['reply'])[:330]}\n")

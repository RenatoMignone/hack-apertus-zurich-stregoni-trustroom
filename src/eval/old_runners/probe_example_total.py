import json,urllib.request,sys
def post(u,d,h={}):
    r=urllib.request.Request(u,json.dumps(d).encode(),{"Content-Type":"application/json",**h});return json.load(urllib.request.urlopen(r,timeout=120))
def get(u,t):
    return json.load(urllib.request.urlopen(urllib.request.Request(u,headers={"Authorization":"Bearer "+t})))
for user in ["lukas","marco"]:
    tok=post("http://localhost:8000/api/auth/login",{"username":user,"password":user+"2026"})
    t=tok.get("access_token") or tok.get("token")
    acc=get("http://localhost:8000/api/accounts",t); acc=acc["items"]
    truth=round(sum(float(a["current_balance_chf"]) for a in acc),2)
    print(user,"truth",truth,len(acc),"accounts")
    for i in range(5):
        try: r=post("http://localhost:3000/api/chat",{"messages":[{"role":"user","content":"How much money do I have in total?"}],"context":{"access_token":t,"page":{"id":"trustroom"},"today":"2026-11-27"}})["reply"]
        except Exception as e: r="ERR "+str(e)
        print(" ",i,r.replace("\n"," ")[:400])

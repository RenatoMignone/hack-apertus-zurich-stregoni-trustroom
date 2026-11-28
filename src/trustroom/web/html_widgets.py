"""HTML dashboard tiles for result blocks whose `view` the declarative format cannot draw (custom-widgets.md §4).

Built in code from the block's spec only (the same rows the chat shows), self-contained (inline CSS, no script, no
CDN) and in the e-banking's colours. Strings are escaped; numbers are formatted Swiss style.
"""

from __future__ import annotations

import datetime as dt
import json
from html import escape

PETROL, NAVY, GREY, LINE, MUTED = "#2E6B66", "#0B1E2A", "#F0F0F0", "#E2E6E8", "#5B6B73"
KIND_COLOUR = {"rent": "#2E6B66", "tax": "#C0392B", "insurance": "#5B7FA6", "subscription": "#D68910",
               "card": "#7D5BA6", "saving": "#58A55C", "other": "#8A979E"}
WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

BASE_CSS = (f"*{{box-sizing:border-box}}html,body{{overflow-x:hidden}}body{{margin:0;font:13px/1.4 -apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
            f"color:{NAVY};background:#fff}}.muted{{color:{MUTED}}}.num{{font-variant-numeric:tabular-nums;white-space:nowrap}}")


def chf(v: float) -> str:
    s = f"{abs(v):,.2f}".replace(",", "'")
    return ("-" if v < 0 else "") + "CHF " + s


def _d(iso: str) -> dt.date:
    return dt.date.fromisoformat(iso[:10])


# ------------------------------------------------------------------------------------------- calendar
KIND_NAMES = {"rent": "Rent", "tax": "Taxes", "insurance": "Insurance", "subscription": "Subscriptions", "card": "Card bill",
              "saving": "Own savings", "income": "Money in", "other": "Other"}


def calendar_month_html(spec: dict) -> tuple[str, int]:
    """Interactive month calendar for the dashboard: today (the real date) is selected, ‹ › page through the months of
    the last year and the scheduled bills ahead, a click on a day lists its payments (booked, or scheduled in the
    e-banking). Everything runs in the tile on the day-by-day data in spec["history"]; no request, no AI."""
    data = json.dumps(spec["history"], ensure_ascii=False).replace("</", "<\\/")
    colours = json.dumps({**KIND_COLOUR, "income": "#3B9B5B"})
    names = json.dumps(KIND_NAMES)
    css = BASE_CSS + (
        f".wrap{{padding:2px 22px 2px 4px}}.top{{display:flex;flex-wrap:wrap;gap:4px 8px;justify-content:space-between;align-items:center;margin-bottom:8px}}"
        f".mon{{font-size:17px;font-weight:700}}.sum{{color:{MUTED};font-size:12px}}"
        f".nav{{display:flex;gap:6px}}.nav button{{font:inherit;font-weight:700;width:30px;height:30px;border-radius:8px;border:1px solid {LINE};"
        f"background:#fff;color:{NAVY};cursor:pointer}}.nav button:hover{{border-color:{PETROL};color:{PETROL}}}.nav button:disabled{{opacity:.35;cursor:default}}"
        f".nav .tod{{width:auto;padding:0 10px;font-size:12px}}"
        f".grid{{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:3px}}.wd{{font-size:10.5px;text-align:center;color:{MUTED};font-weight:600}}"
        f".day{{font:inherit;text-align:left;border:0;cursor:pointer;min-height:34px;min-width:0;overflow:hidden;border-radius:6px;background:{GREY};"
        f"padding:2px 4px;display:flex;flex-direction:column;justify-content:space-between}}"
        f".day span{{font-size:10.5px;color:{MUTED}}}.day.out{{background:transparent;opacity:.45}}"
        f".day.has{{background:#E7F0EF}}.day.has span{{color:{NAVY};font-weight:600}}"
        f".day.today{{outline:2px solid {PETROL};outline-offset:-2px}}.day.sel{{background:{PETROL}}}.day.sel span{{color:#fff;font-weight:700}}"
        f".day:hover{{box-shadow:inset 0 0 0 1px {PETROL}}}"
        f".day b{{display:flex;gap:2px;flex-wrap:wrap}}i{{display:inline-block;width:8px;height:8px;border-radius:50%;flex:0 0 8px}}"
        f".day.sel i{{box-shadow:0 0 0 1px #fff}}"
        f".lg{{display:flex;flex-wrap:wrap;gap:4px 12px;margin:8px 0 6px;font-size:11.5px}}.lg span{{display:inline-flex;align-items:center;gap:5px}}"
        f".dh{{display:flex;justify-content:space-between;gap:8px;padding:8px 0 4px;border-top:1px solid {LINE};font-weight:700}}"
        f".dh .num{{font-weight:600}}ul{{list-style:none;margin:0;padding:0;max-height:170px;overflow-y:auto}}"
        f"li{{display:flex;align-items:center;gap:8px;padding:3px 0;font-size:12.5px}}"
        f".py{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.am{{font-weight:600}}.am.in{{color:#2F7D4A}}"
        f".tag{{font-size:10.5px;color:{PETROL};background:#E7F0EF;border-radius:999px;padding:0 6px}}.empty{{color:{MUTED};font-size:12.5px;padding:4px 0}}")
    script = (
        f"const H={data},C={colours},N={names};"
        "const WD=['Mo','Tu','We','Th','Fr','Sa','Su'],MO=['January','February','March','April','May','June','July','August','September','October','November','December'];"
        "const DN=['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];"
        "const pad=n=>String(n).padStart(2,'0'),iso=d=>d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());"
        "const parse=s=>{const[y,m,d]=s.split('-').map(Number);return new Date(y,m-1,d||1);};"
        "const chf=v=>(v<0?'-':'')+'CHF '+Math.abs(v).toFixed(2).replace(/\\B(?=(\\d{3})+(?!\\d))/g,\"'\");"
        "const T=H.today,first=H.first,last=H.last;let cur=T.slice(0,7),sel=T;"
        "const ym=d=>d.slice(0,7),shift=(m,k)=>{const d=parse(m+'-01');d.setMonth(d.getMonth()+k);return iso(d).slice(0,7);};"
        "function render(){const m=parse(cur+'-01'),start=new Date(m);start.setDate(1-((m.getDay()+6)%7));"
        "const end=new Date(m.getFullYear(),m.getMonth()+1,0);end.setDate(end.getDate()+(6-((end.getDay()+6)%7)));"
        "let out=0,cnt=0;const kinds=new Set();Object.keys(H.days).forEach(k=>{if(ym(k)===cur)H.days[k].forEach(p=>{cnt++;if(p[1]<0)out+=p[1];kinds.add(p[2]);});});"
        "let g=WD.map(w=>'<div class=wd>'+w+'</div>').join('');"
        "for(const d=new Date(start);d<=end;d.setDate(d.getDate()+1)){const k=iso(d),ps=H.days[k]||[];"
        "const ks=[...new Set(ps.map(p=>p[2]))].sort((a,b)=>(a==='other')-(b==='other')).slice(0,4);"
        "const cls='day'+(ym(k)!==cur?' out':'')+(ps.length?' has':'')+(k===T?' today':'')+(k===sel?' sel':'');"
        "g+='<button type=button class=\"'+cls+'\" data-d=\"'+k+'\"><span>'+d.getDate()+'</span><b>'+ks.map(x=>'<i style=\"background:'+(C[x]||C.other)+'\"></i>').join('')+'</b></button>';}"
        "const ps=(H.days[sel]||[]).slice().sort((a,b)=>a[1]-b[1]),sd=parse(sel),tot=ps.reduce((s,p)=>s+p[1],0);"
        "const list=ps.length?ps.map(p=>'<li><i style=\"background:'+(C[p[2]]||C.other)+'\"></i><span class=py>'+esc(p[0])+'</span>'+(p[3]?'<span class=tag>scheduled</span>':'')+"
        "'<span class=\"num am'+(p[1]>0?' in':'')+'\">'+chf(p[1])+'</span></li>').join(''):'<div class=empty>No payments on this day.</div>';"
        "document.getElementById('cal').innerHTML="
        "'<div class=top><div><div class=mon>'+MO[m.getMonth()]+' '+m.getFullYear()+'</div><div class=sum>'+cnt+' payment'+(cnt===1?'':'s')+' · '+chf(-out)+' out</div></div>'+"
        "'<div class=nav><button type=button data-k=-1 aria-label=\"Previous month\"'+(cur<=first?' disabled':'')+'>‹</button>'+"
        "'<button type=button class=tod data-t=1>Today</button><button type=button data-k=1 aria-label=\"Next month\"'+(cur>=last?' disabled':'')+'>›</button></div></div>'+"
        "'<div class=grid>'+g+'</div>'+"
        "'<div class=lg>'+[...kinds].map(x=>'<span><i style=\"background:'+(C[x]||C.other)+'\"></i>'+(N[x]||x)+'</span>').join('')+'</div>'+"
        "'<div class=dh><span>'+DN[sd.getDay()]+', '+sd.getDate()+' '+MO[sd.getMonth()]+' '+sd.getFullYear()+(sel===T?' · today':'')+'</span>'+(ps.length?'<span class=num>'+chf(tot)+'</span>':'')+'</div><ul>'+list+'</ul>';}"
        "function esc(s){return String(s).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));}"
        "document.getElementById('cal').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;"
        "if(b.dataset.d){sel=b.dataset.d;cur=ym(sel);}else if(b.dataset.k){cur=shift(cur,+b.dataset.k);sel=cur===ym(T)?T:cur+'-01';}else if(b.dataset.t){cur=ym(T);sel=T;}render();});"
        "render();")
    html = (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap" id="cal"></div>'
            f'<script>{script}</script></body></html>')
    return html, 600


def calendar_html(spec: dict) -> tuple[str, int]:
    if spec.get("history"):   # the dashboard tile: interactive month view
        return calendar_month_html(spec)
    start, end = _d(spec["start"]), _d(spec["end"])
    rows = spec.get("rows") or []
    by_day: dict[str, list[dict]] = {}
    for r in rows:
        by_day.setdefault(r["due_date"][:10], []).append(r)
    first = start - dt.timedelta(days=start.weekday())
    last = end + dt.timedelta(days=6 - end.weekday())
    weeks = ((last - first).days + 1) // 7
    cells = []
    d = first
    while d <= last:
        bills = by_day.get(d.isoformat(), [])
        inside = start <= d <= end
        cls = "day" + ("" if inside else " out") + (" today" if d == start else "") + (" has" if bills else "")
        label = f"{d.day}" if d.day != 1 else f"{d.day} {MONTHS[d.month - 1]}"
        tip = "; ".join(f"{b['payee']} {chf(b['amount'])}" for b in bills)
        dots = "".join(f'<i style="background:{KIND_COLOUR.get(b.get("kind"), KIND_COLOUR["other"])}"></i>' for b in bills[:4])
        cells.append(f'<div class="{cls}" title="{escape(tip)}"><span>{escape(label)}</span><b>{dots}</b></div>')
        d += dt.timedelta(days=1)
    total = sum(float(r["amount"]) for r in rows)
    legend = "".join(f'<span><i style="background:{KIND_COLOUR.get(x["kind"], KIND_COLOUR["other"])}"></i>{escape(x["label"])} '
                     f'<em class="num">{chf(x["total"])}</em></span>' for x in spec.get("legend") or [])
    items = "".join(f'<li><i style="background:{KIND_COLOUR.get(r.get("kind"), KIND_COLOUR["other"])}"></i>'
                    f'<span class="dt num">{_d(r["due_date"]).strftime("%d.%m.")}</span><span class="py">{escape(r["payee"])}</span>'
                    f'<span class="num am">{chf(float(r["amount"]))}</span></li>' for r in rows[:8])
    more = f'<li class="muted">… and {len(rows) - 8} more</li>' if len(rows) > 8 else ""
    head = (f'<div class="top"><div><div class="muted">{_d(spec["start"]).strftime("%d.%m.")} – {end.strftime("%d.%m.%Y")}</div>'
            f'<div class="big num">{chf(total)}</div></div><div class="cnt">{len(rows)} bill{"s" if len(rows) != 1 else ""}</div></div>')
    css = BASE_CSS + (
        f".wrap{{padding:2px 4px}}.top{{display:flex;flex-wrap:wrap;gap:4px 8px;justify-content:space-between;align-items:flex-end;margin-bottom:8px}}"
        f".big{{font-size:20px;font-weight:700}}.cnt{{background:{GREY};border-radius:999px;padding:2px 10px;font-weight:600;color:{PETROL}}}"
        f".grid{{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:3px}}.wd{{font-size:10.5px;text-align:center;color:{MUTED};font-weight:600}}"
        f".day{{min-height:34px;min-width:0;overflow:hidden;border-radius:6px;background:{GREY};padding:2px 4px;display:flex;flex-direction:column;justify-content:space-between}}"
        f".day span{{font-size:10.5px;color:{MUTED}}}.day.out{{background:transparent;opacity:.45}}"
        f".day.has{{background:#E7F0EF}}.day.has span{{color:{NAVY};font-weight:600}}.day.today{{outline:2px solid {PETROL};outline-offset:-2px}}"
        f".day b{{display:flex;gap:2px;flex-wrap:wrap}}i{{display:inline-block;width:8px;height:8px;border-radius:50%;flex:0 0 8px}}"
        f".lg{{display:flex;flex-wrap:wrap;gap:4px 12px;margin:8px 0 6px;font-size:11.5px}}.lg span{{display:inline-flex;align-items:center;gap:5px}}"
        f".lg em{{font-style:normal;color:{MUTED}}}ul{{list-style:none;margin:0;padding:6px 0 0;border-top:1px solid {LINE}}}"
        f"li{{display:flex;align-items:center;gap:8px;padding:3px 0;font-size:12.5px}}.dt{{color:{MUTED};width:42px}}"
        f".py{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.am{{font-weight:600}}")
    html = (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap">{head}'
            f'<div class="grid">{"".join(f"<div class=wd>{w}</div>" for w in WEEKDAYS)}{"".join(cells)}</div>'
            f'<div class="lg">{legend}</div><ul>{items}{more}</ul></div></body></html>')
    height = 96 + 18 + weeks * 37 + 40 + 24 * min(len(rows), 9) + 16
    return html, max(240, min(height, 1200))


# ------------------------------------------------------------------------------------------- tracker
def tracker_html(spec: dict) -> tuple[str, int]:
    rows = spec.get("rows") or []
    total = float((spec.get("footer") or {}).get("per_month") or 0)
    up = [r for r in rows if r.get("flag") == "up"]
    badge = {"up": ("#FDECEA", "#B03A2E", "▲ "), "announced": ("#FEF5E7", "#B9770E", "▲ "), "telecom": (GREY, MUTED, "")}
    items = []
    for r in rows:
        bg, fg, arrow = badge.get(r.get("flag") or "", ("", "", ""))
        chip = f'<div class="chip" style="background:{bg};color:{fg}">{arrow}{escape(r["change"])}</div>' if r.get("change") else ""
        items.append(f'<li><div class="nm"><div class="n">{escape(r["to"])}</div><div class="muted rh">{escape(r["rhythm"])}</div>{chip}</div>'
                     f'<div class="num pm">{chf(float(r["per_month"]))}<div class="muted rh">per month</div></div></li>')
    head = (f'<div class="top"><div><div class="muted">Subscriptions per month</div><div class="big num">{chf(total)}</div></div>'
            + (f'<div class="warn">{len(up)} got more expensive</div>' if up else '<div class="ok">No price changes</div>') + '</div>')
    css = BASE_CSS + (
        f".wrap{{padding:2px 4px}}.top{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;margin-bottom:6px;gap:4px 8px}}"
        f".big{{font-size:20px;font-weight:700}}.warn{{background:#FDECEA;color:#B03A2E;border-radius:999px;padding:2px 10px;font-weight:600;white-space:nowrap}}"
        f".ok{{background:#E7F0EF;color:{PETROL};border-radius:999px;padding:2px 10px;font-weight:600}}"
        f"ul{{list-style:none;margin:0;padding:0}}li{{display:flex;justify-content:space-between;gap:10px;padding:7px 0;border-top:1px solid {LINE}}}"
        f".nm{{min-width:0;flex:1}}.n{{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.rh{{font-size:11px}}"
        f".pm{{text-align:right;font-weight:600}}.chip{{display:inline-block;margin-top:3px;border-radius:6px;padding:1px 7px;font-size:11.5px;font-weight:600}}")
    html = (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap">{head}'
            f'<ul>{"".join(items)}</ul></div></body></html>')
    height = 96 + sum(76 if r.get("change") else 50 for r in rows) + 16   # one column wide: chips wrap to two lines
    return html, max(200, min(height, 1200))


# ------------------------------------------------------------------------------------------- savings goal rings
STATE_COLOUR = {"done": PETROL, "on_track": PETROL, "stalled": "#B9770E"}


def _ring(pct: int, colour: str, size: int = 112, stroke: int = 11) -> str:
    r = (size - stroke) / 2
    circ = 2 * 3.14159265 * r
    dash = circ * max(0, min(pct, 100)) / 100
    c = size / 2
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" role="img" aria-label="{pct} percent saved">'
            f'<circle cx="{c}" cy="{c}" r="{r:.1f}" fill="none" stroke="{GREY}" stroke-width="{stroke}"/>'
            f'<circle cx="{c}" cy="{c}" r="{r:.1f}" fill="none" stroke="{colour}" stroke-width="{stroke}" stroke-linecap="round" '
            f'stroke-dasharray="{dash:.1f} {circ:.1f}" transform="rotate(-90 {c} {c})"/>'
            f'<text x="50%" y="50%" text-anchor="middle" dominant-baseline="central" font-size="22" font-weight="700" fill="{NAVY}">{pct}%</text></svg>')


def _slider_max(missing: float) -> tuple[int, int]:
    """(max, step) of the what-if slider: enough to reach the goal within about a year, in round steps."""
    top = max(500, min(3000, -(-int(missing / 12) // 50) * 50))
    return top, (25 if top <= 1000 else 50)


def goals_html(spec: dict) -> tuple[str, int]:
    """Progress rings, and for every goal not yet covered a «what if I save more per month?» slider. The slider only
    adds the chosen amount to the pace computed from the bookings (last 6 months) and recounts the months to the goal:
    plain arithmetic in the tile, on the customer's own figures. A calculation, not a forecast or advice."""
    rows = spec.get("rows") or []
    today = (spec.get("today") or dt.date.today().isoformat())[:10]
    sliders = 0
    if not rows:
        body = '<p class="muted">No savings goal is set on your accounts yet. Ask the TrustRoom to plan one, e.g. «Greece in 12 months, CHF 2\'000».</p>'
    else:
        parts = []
        for i, r in enumerate(rows):
            target, bal, pace = float(r["target"]), float(r["balance"]), float(r.get("per_month_6m") or 0)
            what_if = ""
            if bal < target:
                sliders += 1
                top, step = _slider_max(target - bal)
                what_if = (f'<div class="wi" data-target="{target:.2f}" data-balance="{bal:.2f}" data-pace="{pace:.2f}">'
                           f'<div class="q">What if I save <b class="x num">CHF 0</b> more per month?</div>'
                           f'<input type="range" min="0" max="{top}" step="{step}" value="0" aria-label="Extra saving per month, goal {i + 1}">'
                           f'<div class="res" aria-live="polite"></div></div>')
            parts.append(
                f'<div class="goal"><div class="top">{_ring(int(r["pct"]), STATE_COLOUR.get(r.get("state"), PETROL))}'
                f'<div class="txt"><div class="g">{escape(r["goal"])}</div>'
                f'<div class="num">{chf(bal)} <span class="muted">of {chf(target)}</span></div>'
                f'<div class="w {escape(r.get("state") or "")}">{escape(r["when"])}</div>'
                f'<div class="muted acc">{escape(r["account"])}</div></div></div>{what_if}</div>')
        body = "".join(parts)
        if sliders:
            body += '<p class="muted note">A calculation with your own figures (pace of the last 6 months plus the amount you choose), not a forecast or advice.</p>'
    css = BASE_CSS + (
        f".wrap{{padding:2px 22px 2px 4px}}.goal{{padding:8px 0}}.goal+.goal{{border-top:1px solid {LINE}}}"
        f".top{{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px}}"
        f".txt{{min-width:0;flex:1 1 150px}}.g{{font-weight:700;font-size:14px;overflow-wrap:anywhere}}.w{{margin-top:4px;font-weight:600;color:{PETROL}}}"
        f".w.stalled{{color:#B9770E}}.acc{{font-size:11.5px;margin-top:2px}}svg{{flex:0 0 auto}}"
        f".wi{{margin-top:10px;padding:10px 12px;border-radius:10px;background:{GREY}}}.q{{font-size:12.5px}}"
        f"input[type=range]{{width:100%;margin:8px 0 4px;accent-color:{PETROL}}}"
        f".res{{font-size:12.5px;font-weight:600;color:{NAVY}}}.res .better{{color:{PETROL}}}.note{{font-size:11px;margin:8px 0 0}}")
    script = (
        f"const T=new Date({json.dumps(today)}+'T00:00:00');"
        "const M=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];"
        "const chf=v=>'CHF '+v.toFixed(0).replace(/\\B(?=(\\d{3})+(?!\\d))/g,\"'\");"
        "const when=n=>{const d=new Date(T.getFullYear(),T.getMonth()+n,1);return M[d.getMonth()]+' '+d.getFullYear();};"
        "const months=(miss,per)=>per>0?Math.ceil(miss/per-1e-9):null;"
        "document.querySelectorAll('.wi').forEach(w=>{"
        "const t=+w.dataset.target,b=+w.dataset.balance,p=+w.dataset.pace,miss=t-b,"
        "s=w.querySelector('input'),x=w.querySelector('.x'),res=w.querySelector('.res');"
        "const p0=Math.max(p,0),base=months(miss,p0);"
        "const draw=()=>{const e=+s.value;x.textContent=chf(e);const n=months(miss,p0+e);"
        "if(n===null){res.textContent='In the last 6 months this account did not grow. Move the slider: when would you get there saving every month from now?';return;}"
        "const at=n+' month'+(n===1?'':'s')+' ('+when(n)+')';"
        "if(e===0||base===null){res.innerHTML=(e===0?'At your current pace: ':'Goal reached in ')+at+(e===0?'':'.');return;}"
        "res.innerHTML='Goal reached in <span class=better>'+at+'</span> instead of '+base+' months ('+when(base)+').';};"
        "s.addEventListener('input',draw);draw();});")
    html = (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap">{body}</div>'
            f'<script>{script}</script></body></html>')
    return html, max(160, 20 + 132 * max(1, len(rows)) + 190 * sliders + (50 if sliders else 0))   # room for the text under a narrow ring


def goal_ring_html(spec: dict) -> tuple[str, int]:
    """One goal widget (tools/afford_horizon.goal_block): a progress ring in the e-banking's petrol, the status line
    («Goal reached: you can go to Rio de Janeiro» / «40 % saved · CHF 500.00 per month for 6 months») and the account
    line. The declarative donut drew a full red circle for a reached goal, which reads as an alarm."""
    pct = int(spec.get("progress_pct") or 0)
    body = (f'<div class="goal">{_ring(pct, PETROL, 104, 11)}<div class="txt">'
            f'<div class="g">{escape(spec.get("subtitle") or "")}</div>'
            f'<div class="num">{chf(float(spec.get("saved") or 0))}</div><div class="muted of">of {chf(float(spec.get("target") or 0))}</div>'
            f'</div></div><p class="muted foot">{escape(spec.get("footnote") or "")}</p>')
    css = BASE_CSS + (f".wrap{{padding:2px 4px}}.goal{{display:flex;align-items:center;gap:16px;padding:6px 0}}.txt{{min-width:0}}"
                      f".g{{font-weight:700;font-size:15px;color:{PETROL};overflow-wrap:anywhere}}.num{{margin-top:6px;font-weight:700;font-size:15px;white-space:nowrap}}.of{{white-space:nowrap}}"
                      f".foot{{font-size:11.5px;margin:10px 0 0}}svg{{flex:0 0 auto}}")
    html = f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="wrap">{body}</div></body></html>'
    return html, 260


VIEWS = {"calendar": calendar_html, "tracker": tracker_html, "goals": goals_html, "goal_ring": goal_ring_html}

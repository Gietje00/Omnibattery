"""Energiecentrum charts. Each series is self-contained in exported Lovelace YAML."""

if __package__:
    from .dashboard_preview import PREVIEW
else:
    from dashboard_preview import PREVIEW

TIMELINE = "sensor.omnibattery_daily_operation_timeline"
BUY = "sensor.omnibattery_inkoopprijs"
SELL = "sensor.omnibattery_terugleverprijs"
BLUE, GREEN, GOLD = "#3b82f6", "#059669", "#eab308"
ACTIONS = (
    ("Netladen", "#1aaa72", "grid"),
    ("Zonneladen", GOLD, "solar"),
    ("Ontladen", BLUE, "discharge"),
    ("Vasthouden / stilstand", "#f59e0b", "idle"),
    ("Minimum SOC", "#64748b", "floor"),
    ("Meerdere acties", "#a855f7", "mixed"),
)
# HA stores a fixed 96-cell wall-clock day. Reconstruct local clock times
# rather than adding 24 elapsed hours across a daylight saving transition.
BASE = r"""
const a=entity.attributes||{}, lo=start.getTime(), hi=end.getTime(), now=Date.now();
const num=v=>(typeof v==='string'||typeof v==='number')&&String(v).trim()!==''&&Number.isFinite(+v)?+v:null;
const pos=v=>num(v)!==null&&+v>=0?+v:null;
const pct=v=>pos(v)!==null&&+v<=100?+v:null;
const at=(s,i)=>num(s?.[i]);
const out=[];
const put=(t,v)=>{if(Number.isFinite(t)&&t>=lo&&t<=hi+1)out.push([Math.min(t,hi),num(v)]);};
const done=()=>out.some(p=>p[1]!==null)?[...new Map(out)].sort((x,y)=>x[0]-y[0]):[];
const q=900000;
"""
DAY = r"""
const o=a.operations||{}, s=a.series||{}, date=a.local_date||entity.state;
if(!/^\d{4}-\d{2}-\d{2}$/.test(date))return [];
const midnight=new Date(date+'T00:00:00'), minutes=pos(a.interval_minutes) || 15;
const n=Math.min(96,pos(a.interval_count)||96);
const ts=i=>{const d=new Date(midnight);d.setMinutes(i*minutes);return d.getTime();};
const current=Number.isInteger(a.current_index)?a.current_index:Array.from({length:n},(_,i)=>i).filter(i=>ts(i)<=now).length-1;
const skip=i=>a.dst_skipped?.[i]||new Date(ts(i)).getHours()!==Math.floor(i*minutes/60);
const fresh=a.stale!==true&&entity.state!=='unavailable'&&a.timeline_available!==false;
const future=fresh&&Array.isArray(a.extended_projection)?a.extended_projection:[];
"""
ROWS = r"""
const rows=(list)=>Array.isArray(list)?list.filter(Boolean).map(r=>({...r,t:Date.parse(r.start),u:Date.parse(r.end)}))
.filter(r=>Number.isFinite(r.t)&&Number.isFinite(r.u)&&r.u>r.t&&r.u>lo&&r.t<hi).sort((a,b)=>a.t-b.t):[];
"""
STEP = r"""
let cursor=lo;
for(const r of blocks.sort((a,b)=>a.t-b.t)){
 const t=Math.max(cursor,r.t),u=Math.min(hi,r.u);
 if(!(u>t))continue;
 if(t>cursor){put(cursor,null);put(t-1,null);}
 put(t,r.v);put(u-1,r.v);cursor=u;
}
if(cursor<hi){put(cursor,null);put(hi,null);}
return done();
"""
CLASSIFY = r"""
const floor=pct(hass.states['sensor.omni_tools_accus']?.attributes?.min_soc);
const idle=v=>floor===null||pct(v)===null?null:+v<=floor+0.25?'floor':'idle';
const classify=(m,v)=>!Number.isInteger(m)||m<0||m>7?null:
 m===1?'solar':m===2?'grid':m===4?'discharge':m!==0?'mixed':idle(v);
const blocks=[];
const add=(t,u,k)=>blocks.push({t,u,v:k==null?null:k===kind?1:0});
"""
MASKS = r"""
for(let i=0;i<n;i++){
 const past=i<current;
 if(skip(i)||(past?!(at(s.actual_coverage_s,i)>0):(!fresh||o.planned_source?.[i]==null)))continue;
 add(ts(i),ts(i)+minutes*60000,classify(at(past?o.actual_action_mask:o.planned_action_mask,i),at(past?o.actual_soc_pct:o.planned_soc_pct,i)));
}
for(const r of rows(future))add(r.t,r.u,classify(num(r.action_mask),r.soc_end_pct));
"""
TRIAL = r"""
const stamp=Date.parse(a.generated);
if(!Number.isFinite(stamp)||stamp>now+60000||now-stamp>900000||entity.state==='unavailable')return [];
const trial=rows(a.intervals);
"""
TRIAL_MASKS = r"""
for(const r of trial){
 const k=({Netladen:'grid',Zonneladen:'solar',Ontladen:'discharge',Vasthouden:idle(r.soc??r.p1)})[r.action];
 add(r.t,r.u,k);
}
"""
TRIAL_VALUES = r"""
if(kind==='soc'&&!a.with_prices)return [];
if(kind!=='car'&&trial.length)put(Math.max(stamp,trial[0].t),pct(a.start_soc));
let prev=0;
for(const r of trial){
 if(prev&&r.t>prev)put(prev+1,null);
 if(kind==='car')put((r.t+r.u)/2,pos(r.car));
 else put(r.u,pct(r[kind]));
 prev=r.u;
}
return done();
"""
SOC = r"""
if(kind==='actual'){
 for(let i=0;i<n&&i<=current;i++){
  if(skip(i))continue;
  put(Math.min(ts(i)+minutes*60000,now),pct(o.actual_soc_pct?.[i]));
 }
}else if(fresh){
 if(current>0&&current<=n)put(ts(current),pct(o.actual_soc_pct?.[current-1]));
 for(let i=Math.max(0,current);i<n;i++){
  if(skip(i))continue;
  put(ts(i)+minutes*60000,o.planned_source?.[i]==null?null:pct(o.planned_soc_pct?.[i]));
 }
 let prev=0;
 for(const r of rows(future)){
  if(prev&&r.t>prev)put(prev+1,null);
  if(!prev&&r.t>=lo&&pct(r.soc_start_pct)!==null)put(r.t,pct(r.soc_start_pct));
  put(r.u,pct(r.soc_end_pct));prev=r.u;
 }
}
return done();
"""
COST = r"""
const state=id=>hass.states[id]?.state;
const confirmed=state('input_boolean.omni_tools_config_confirmed')==='on';
const source=state('input_text.omni_tools_price_source');
const tariff=kind==='buy'?'sensor.omnibattery_inkoopprijs':'sensor.omnibattery_terugleverprijs';
const valid=id=>state(id)!=null&&!['unknown','unavailable'].includes(state(id));
const get=id=>valid(id)?rows(hass.states[id]?.attributes?.[key]).filter(r=>num(r.value)!==null):[];
const fee=num(state('input_number.omni_allin_opslag'));
const discount=num(state('input_number.omni_export_aftrek'));
const vat=num(state('input_number.omni_export_btw_factor'));
const blocks=confirmed?get(tariff).map(r=>({...r,v:num(r.value)})):[];
const meta=hass.states[source]?.attributes||{};
const safe=['EUR/kWh','€/kWh'].includes(meta.unit_of_measurement)&&meta.price_in_cents!==true;
const provisional=source==='sensor.omnibattery_nl_uurprijs_incl_btw'&&fee>0&&fee<=1;
if(safe&&(kind==='buy'?fee!==null&&(confirmed||provisional):confirmed&&discount!==null&&vat>0)){
 for(const r of get(source)){
  if(!blocks.some(b=>b.t<r.u&&b.u>r.t))
   blocks.push({...r,v:kind==='buy'?+r.value+fee:+r.value/vat-discount});
 }
}
"""
POWER = r"""
if(minutes!==15)return [];
for(let i=0;i<n&&i<=current;i++){
 if(skip(i))continue;
 const battery=kind==='battery';
 const sec=at(s[battery?'actual_coverage_s':kind+'_actual_coverage_s'],i);
 let e=pos(s[kind+'_actual_kwh']?.[i]);
 if(battery){
  const m=at(o.actual_action_mask,i);
  let c=pos(o.actual_charge_to_battery_kwh?.[i]),d=pos(o.actual_discharge_from_battery_kwh?.[i]);
  if(Number.isInteger(m)&&m>=0&&m<=7){if(c===null&&!(m&3))c=0;if(d===null&&!(m&4))d=0;}
  e=c===null||d===null?null:c-d;
 }
 put(Math.min(ts(i)+q/2,now),sec>0&&e!==null?Math.round(e*3600000/sec):null);
}
return done();
"""
HOUR = r"""
if(minutes!==15||(forecast&&!fresh))return [];
for(let i=0;i<n;i+=4){
 const t=ts(i),u=t+4*q;
 if(skip(i)||(forecast?u<=now:t>=now))continue;
 let total=0,covered=0;
 for(let j=i;j<Math.min(n,i+4);j++){
  if(skip(j))continue;
  const e=pos(s[kind+(forecast?'_forecast_kwh':'_actual_kwh')]?.[j]);
  if(e===null)continue;
  const sec=forecast?900:at(s[kind+'_actual_coverage_s'],j);
  const elapsed=forecast?900:Math.min(900,(now-ts(j))/1000);
  if(!(sec>0)||sec>elapsed+5)continue;
  covered+=Math.min(elapsed,sec);total+=e;
 }
 const currentHour=t<now&&now<u;
 const estimate=currentHour&&!forecast;
 put(currentHour?now:t+2*q,estimate?(covered>=60?total*3600/covered:null):covered>=(forecast?3600:3420)?total:null);
}
return done();
"""
PROJECTION = r"""
const cells=new Map(rows(future).filter(r=>r.u-r.t===q).map(r=>[r.t,r]));
if(!cells.size)return [];
for(let t=lo;t+q<=hi+1;t+=hourly?4*q:q){
 const r=cells.get(t);
 if(hourly){
  const values=[0,1,2,3].map(j=>pos(cells.get(t+j*q)?.[kind+'_kwh']));
  put(t+2*q,values.includes(null)?null:values.reduce((x,y)=>x+y,0));
 }else if(columns){
  put(t+q/2,pos(r?.[kind]));
 }else{
  let e=pos(r?.[kind+'_kwh']);
  if(kind==='battery'){
   const m=num(r?.action_mask);
   const part=(key,bit)=>pos(r?.[key])??(Number.isInteger(m)&&m>=0&&m<=7&&!(m&bit)?0:null);
   const g=part('grid_to_battery_kwh',2),v=part('solar_to_battery_kwh',1),d=part('discharge_from_battery_kwh',4);
   e=[g,v,d].includes(null)?null:g+v-d;
  }
  put(t+q/2,e===null?null:Math.round(e*4000));
 }
}
return done();
"""
ARCHIVE = r"""
for(const p of (Array.isArray(a.points)?a.points:[])){
 if(Array.isArray(p)&&num(p[0])>0)put(+p[0],p[1]);
}
return done();
"""


def series(
    name,
    color,
    kind,
    js,
    unit="",
    precision=0,
    *,
    entity=TIMELINE,
    style="line",
    dashed=False,
    step=False,
):
    item = {
        "entity": entity,
        "name": name,
        "color": color,
        "type": style,
        "stroke_width": 0 if style == "area" else 2,
        "extend_to": False,
        "float_precision": precision,
        "show": {"legend_value": False, "in_header": False},
    }
    if js:
        item["data_generator"] = f"const kind='{kind}';\n" + BASE + js
    if unit:
        item["unit"] = unit
    if style != "column":
        item["curve"] = "stepline" if step else "straight"
    if dashed:
        item["stroke_dash"] = 4
    if style == "area":
        item["opacity"] = 1
    return item


def chart(
    title,
    lines,
    period="today",
    *,
    height=235,
    axis=None,
    span="24h",
    frequency="2min",
    empty="Geen tijdlijngegevens beschikbaar",
):
    future = period == "tomorrow"
    history = span != "24h"
    cfg = {
        "chart": {
            "height": height,
            "animations": {"enabled": False},
            "zoom": {"enabled": history},
            "toolbar": {"show": history},
        },
        "xaxis": {
            "type": "datetime",
            "tickAmount": 6,
            "labels": {
                "datetimeUTC": False,
                "format": "dd MMM yy" if history else "HH:mm",
            },
        },
        "tooltip": {"x": {"format": "dd-MM-yy HH:mm" if history else "dd-MM HH:mm"}},
        "legend": {"show": True, "position": "bottom"},
        "dataLabels": {"enabled": False},
        "markers": {"size": 0},
        "noData": {"text": empty},
    }
    if height == 155:
        cfg.update(
            grid={"show": False},
            fill={"type": "solid", "opacity": 1},
            stroke={"width": 0},
        )
    card = {
        "type": "custom:apexcharts-card",
        "layout": "classic",
        "header": {"show": True, "title": title, "show_states": False},
        "graph_span": span,
        "update_interval": frequency,
        "grid_options": {"columns": 12, "rows": "auto"},
        "apex_config": cfg,
        "series": lines,
    }
    if period == "rolling":
        card["span"] = {"start": "hour"}
    elif future:
        card["span"] = {"start": "day", "offset": "+1d"}
    elif not history:
        card["span"] = {"start": "day"}
    else:
        card["span"] = {"end": "day"}
    if not future and not history:
        card["now"] = {"show": True, "label": "Nu"}
    if axis:
        card["yaxis"] = [axis]
    return card


def actions(period="rolling", trial=False):
    title = "Accuacties" if period != "rolling" else "Accuplanning · komende 24 uur"
    js = ROWS + CLASSIFY + ((TRIAL + TRIAL_MASKS) if trial else (DAY + MASKS)) + STEP
    return chart(
        ("Proef · " if trial else "") + title,
        [
            series(
                name,
                color,
                key,
                js,
                entity=PREVIEW if trial else TIMELINE,
                style="area",
                step=True,
            )
            for name, color, key in ACTIONS
            if not trial or key != "mixed"
        ],
        period,
        height=155,
        axis={"min": 0, "max": 1, "show": False},
    )


def soc(period="rolling", trial=False):
    lines = []
    if trial:
        title = "Proef · accupercentage per scenario"
        lines = [
            series(
                name,
                color,
                key,
                ROWS + TRIAL + TRIAL_VALUES,
                "%",
                1,
                entity=PREVIEW,
                dashed=key == "soc",
            )
            for name, color, key in (
                ("Alleen P1", BLUE, "p1"),
                ("Met prijzen", "#65a30d", "soc"),
            )
        ]
    else:
        title = {
            "rolling": "SOC · komende 24 uur",
            "today": "Accupercentage · gemeten / gepland",
            "tomorrow": "Accupercentage · gepland",
        }[period]
        if period == "today":
            lines.append(
                series("Werkelijk SOC", GREEN, "actual", DAY + ROWS + SOC, "%", 1)
            )
        lines.append(
            series(
                "Gepland SOC", "#65a30d", "plan", DAY + ROWS + SOC, "%", 1, dashed=True
            )
        )
    return chart(title, lines, period, axis={"min": 0, "max": 100, "decimals": 0})


def prices(period, *, legacy=False):
    name = "vandaag" if period == "today" else "morgen"
    js = "const key='raw_" + period + "';" + ROWS + COST
    floor = """
if (state('input_boolean.omni_export_floor_zero') === 'on') {
 for (const r of blocks) r.v = Math.max(0, r.v);
}
"""
    return chart(
        "Inkoop all-in & teruglevering · " + name,
        [
            series(
                title,
                color,
                key,
                js + (floor if key == "sell" and not legacy else "") + STEP,
                "€/kWh",
                5,
                step=True,
                entity="input_text.omni_tools_price_source",
            )
            for title, color, key in (
                ("Inkoop (indicatief tot bevestiging)", BLUE, "buy"),
                ("Terugleververgoeding", "#e58b4a", "sell"),
            )
        ],
        period,
        height=245,
        axis={"decimals": 4},
        empty="Geen tarieven beschikbaar",
    )


def power(period):
    actual = period == "today"
    js = DAY + (
        POWER if actual else ROWS + "const hourly=false,columns=false;" + PROJECTION
    )
    return chart(
        ("Werkelijk" if actual else "Verwacht") + " vermogen · kwartiergemiddelde",
        [
            series(name, color, key, js, "W")
            for name, color, key in (
                ("Huisverbruik", BLUE, "consumption"),
                ("Zon", GOLD, "solar"),
                ("Accu (+ laden / − ontladen)", GREEN, "battery"),
            )
        ],
        period,
        height=245,
        axis={"decimals": 0},
    )


def hours(period):
    lines = []
    for name, color, forecast_color, key in (
        ("Zon", "#d6a300", GOLD, "solar"),
        ("Verbruik", "#2563eb", "#60a5fa", "consumption"),
    ):
        if period == "today":
            lines.append(
                series(
                    name + " werkelijk / lopend geschat",
                    color,
                    key,
                    DAY + "const forecast=false;" + HOUR,
                    "kWh",
                    3,
                )
            )
            js = DAY + "const forecast=true;" + HOUR
        else:
            js = DAY + ROWS + "const hourly=true,columns=false;" + PROJECTION
        lines.append(
            series(name + " verwacht", forecast_color, key, js, "kWh", 3, dashed=True)
        )
    return chart(
        "Zon & verbruik · kWh per uur",
        lines,
        period,
        height=230,
        axis={"min": 0, "decimals": 2},
        frequency="1min",
    )


def energy():
    return chart(
        "Accuacties · geplande energie",
        [
            series(
                name,
                color,
                key,
                DAY + ROWS + "const hourly=false,columns=true;" + PROJECTION,
                "kWh",
                3,
                style="column",
            )
            for (name, color, _), key in zip(
                ACTIONS[:3],
                (
                    "grid_to_battery_kwh",
                    "solar_to_battery_kwh",
                    "discharge_from_battery_kwh",
                ),
                strict=True,
            )
        ],
        "tomorrow",
        height=245,
        axis={"min": 0, "decimals": 2},
    )


def trial_car():
    return chart(
        "Proef · autolading uit het net per kwartier",
        [
            series(
                "Extra autolading",
                "#9333ea",
                "car",
                ROWS + TRIAL + TRIAL_VALUES,
                "kWh",
                3,
                entity=PREVIEW,
                style="column",
            )
        ],
        "rolling",
        height=190,
        axis={"min": 0, "decimals": 2},
    )


SCENARIOS = (
    ("dynamisch_met", "Dynamisch met accu", "#2563eb"),
    ("dynamisch_zonder", "Dynamisch zonder accu", "#f97316"),
    ("vast_met", "Vast met virtuele accu", "#9333ea"),
    ("vast_zonder", "Vast zonder accu", "#64748b"),
)
SAVINGS = (
    ("besparing_accu", "Accuvoordeel dynamisch", "#16a34a"),
    ("besparing_contract_zonder", "Contractvoordeel zonder accu", "#9333ea"),
    ("besparing_totaal", "Gecombineerde besparing", "#2563eb"),
)


def financial(title, group, span, benefit=False):
    lines = group in ("vandaag", "cumulatief")
    return chart(
        title,
        [
            series(
                name,
                color,
                "",
                ARCHIVE,
                "€",
                2,
                entity=f"sensor.omni_archief_grafiek_{group}_{key}",
                style="line" if lines else "column",
            )
            for key, name, color in (SAVINGS if benefit else SCENARIOS)
        ],
        height=300,
        span=span,
        axis={"decimals": 2},
        frequency="5min",
        empty="Nog geen vergelijkbare meetperiode",
    )


def ledger(benefit=False):
    keys = (
        (("besparing", "Netto", "#16a34a"), ("gecorrigeerd", "Gecorrigeerd", "#8b5cf6"))
        if benefit
        else (("met", "Met accu", "#2563eb"), ("zonder", "Zonder accu", "#f97316"))
    )
    return chart(
        "Besparing vandaag" if benefit else "Cumulatieve stroomkosten vandaag",
        [
            series(
                name,
                color,
                "",
                None,
                "€",
                2,
                entity=f"sensor.omnibattery_kosten_{key}_vandaag",
            )
            for key, name, color in keys
        ],
        height=250,
        axis={"decimals": 2},
        frequency="1min",
        empty="Nog geen kosten geregistreerd",
    )

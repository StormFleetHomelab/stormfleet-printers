#!/usr/bin/env python3
"""A standalone web page for Bambu Lab printers, fed by Home Assistant.

This began as one page of a larger home dashboard. The dashboard already
fetched the *entire* Home Assistant state list every ten seconds to draw
two small printer status cards, and threw almost all of it away. This
page is what happens when you keep the rest: a per-printer view with the
current job, temperatures, AMS trays drawn as spools in the colour each
tray actually reports, and the chamber camera still.

Standard library only. Two ways to run it:

  Sample mode (default):  python3 printers_page.py
      Serves the page from sample_data.json. No Home Assistant needed.

  Home Assistant mode:    copy config.example.json to config.json, fill
      in your HA address and printer prefixes, then
      HA_TOKEN=<long-lived access token> python3 printers_page.py
      The token is read from the environment only. It is never read
      from, or written to, any file in this repo.

Then open http://<host>:8090/ (see --host / --port).
"""

import argparse
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
# config.json (copy config.example.json) may set:
#   ha_url            base URL of your Home Assistant, e.g. http://ha:8123
#   ha_dashboard_url  optional link target for the house icon in each
#                     printer header (e.g. your own HA printer dashboard)
#   poll_seconds      /api/states poll interval (default 10)
#   media_seconds     camera still / cover refresh interval (default 60)
#   printers          list of {key, name, model, prefix, ams_prefix}
#                     prefix     = the entity prefix the ha-bambulab
#                                  integration uses for this printer, i.e.
#                                  sensor.<prefix>_print_status
#                     ams_prefix = prefix for the AMS entities; defaults
#                                  to prefix. On some installs the AMS
#                                  entities live under a second prefix —
#                                  if your trays do not show up, check
#                                  what sensor.<prefix>_ams_1_tray_1 is
#                                  actually called and set this to match.
# The HA token comes from the HA_TOKEN environment variable, always.

def load_config():
    path = os.environ.get("PRINTERS_CONFIG") or os.path.join(HERE, "config.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

CONFIG = load_config()
HA_URL = (CONFIG.get("ha_url") or "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
HA_DASHBOARD_URL = CONFIG.get("ha_dashboard_url") or None
PRINTERS = CONFIG.get("printers") or []
POLL_SECONDS = float(CONFIG.get("poll_seconds", 10))
MEDIA_SECONDS = float(CONFIG.get("media_seconds", 60))
HA_MODE = bool(HA_URL and HA_TOKEN and PRINTERS)

STATE = {"updated": 0, "printer_detail": {"stale": True, "updated": 0, "printers": []}}
STATE_LOCK = threading.Lock()
MEDIA = {}          # (printer key, "cam"|"cover") -> bytes
MEDIA_LOCK = threading.Lock()

# --------------------------------------------------------------------------
# Extraction: HA states dict -> the normalized printer_detail structure
# --------------------------------------------------------------------------
# The page renders only this structure, so anything that can produce it
# can feed the page. This adapter builds it from the ha-bambulab
# integration's entities (sensor.<prefix>_..., sensor.<ams_prefix>_ams_1_...).

def bambu_detail(st, pfx, ams_pfx):
    g = lambda eid: st.get(eid, {}).get("state")
    def gv(eid):
        v = g(eid)
        return None if v in (None, "unknown", "unavailable") else v
    def num(eid):
        try: return float(g(eid))
        except Exception: return None
    def at(eid):
        return st.get(eid, {}).get("attributes", {}) or {}
    S = lambda sfx: f"sensor.{pfx}_{sfx}"
    B = lambda sfx: f"binary_sensor.{pfx}_{sfx}"
    A = lambda sfx: f"sensor.{ams_pfx}_ams_1_{sfx}"
    trays = []
    for n in range(1, 5):
        a = at(A(f"tray_{n}"))
        trays.append({"n": n, "name": gv(A(f"tray_{n}")) or a.get("name") or "empty",
                      "color": (a.get("color") or "#888888")[:7],
                      "active": bool(a.get("active")), "empty": bool(a.get("empty"))})
    ea = at(f"sensor.{ams_pfx}_externalspool_external_spool")
    ext = {"name": gv(f"sensor.{ams_pfx}_externalspool_external_spool") or "—",
           "color": (ea.get("color") or "#888888")[:7], "active": bool(ea.get("active"))}
    active_fil = "None"
    for t in trays:
        if t["active"]:
            active_fil = t["name"]
            break
    else:
        if ext["active"]:
            active_fil = ext["name"]
    objs = at(S("printable_objects")).get("objects") or {}
    bed_type = (gv(S("print_bed_type")) or "").replace("_", " ") or None
    nozzle_type = (gv(S("nozzle_type")) or "").replace("_", " ") or None
    return {
        "status": gv(S("print_status")), "stage": gv(S("current_stage")),
        "progress": num(S("print_progress")), "task": gv(S("task_name")),
        "gcode": gv(S("gcode_file_downloaded")), "layer": num(S("current_layer")),
        "layers": num(S("total_layer_count")), "remaining_h": num(S("remaining_time")),
        "elapsed": gv(S("print_elapsed_time")), "start_time": gv(S("start_time")),
        "end_time": gv(S("end_time")),
        "objects": sorted(set(objs.values())) if isinstance(objs, dict) else [],
        "weight": gv(S("print_weight")), "length": gv(S("print_length")),
        "speed": gv(S("speed_profile")), "bed_type": bed_type,
        "nozzle": num(S("nozzle_temperature")), "nozzle_t": num(S("nozzle_target_temperature")),
        "bed": num(S("bed_temperature")), "bed_t": num(S("bed_target_temperature")),
        "nozzle_size": gv(S("nozzle_size")), "nozzle_type": nozzle_type,
        "usage": gv(S("total_usage")), "sd": gv(S("sd_card_status")),
        "hms_count": at(B("hms_errors")).get("Count", 0), "hms": gv(B("hms_errors")),
        "print_error": gv(B("print_error")), "firmware": gv(B("firmware")),
        "mqtt": gv(S("mqtt_connection_mode")),
        "light": gv(f"light.{pfx}_chamber_light"), "timelapse": gv(B("timelapse")),
        "last_timelapse": gv(S("last_timelapse")),
        "online": g(B("online")) == "on", "active_tray": gv(S("active_tray")),
        "active_filament": active_fil,
        "ams": {"status": gv(A("status")), "temp": num(A("temperature")),
                "humidity": num(A("humidity")), "trays": trays, "ext": ext},
    }

# --------------------------------------------------------------------------
# Polling
# --------------------------------------------------------------------------

def ha_get(path):
    req = urllib.request.Request(HA_URL + path,
                                 headers={"Authorization": "Bearer " + HA_TOKEN})
    return urllib.request.urlopen(req, timeout=15).read()

def poll_loop():
    while True:
        try:
            raw = json.loads(ha_get("/api/states"))
            st = {e["entity_id"]: e for e in raw}
            entries = []
            for p in PRINTERS:
                pfx = p["prefix"]
                entries.append({
                    "key": p["key"], "name": p.get("name", p["key"]),
                    "model": p.get("model", ""),
                    "detail": bambu_detail(st, pfx, p.get("ams_prefix") or pfx),
                })
            now = int(time.time())
            detail = {"stale": False, "updated": now, "printers": entries}
            if HA_DASHBOARD_URL:
                detail["ha_dashboard_url"] = HA_DASHBOARD_URL
            with STATE_LOCK:
                STATE["updated"] = now
                STATE["printer_detail"] = detail
        except Exception:
            # Keep the last good data and say so, rather than blanking.
            with STATE_LOCK:
                old = STATE["printer_detail"]
                if old.get("printers"):
                    STATE["printer_detail"] = dict(old, stale=True)
        time.sleep(POLL_SECONDS)

def media_loop():
    while True:
        try:
            got = {}
            for p in PRINTERS:
                pfx = p["prefix"]
                for kind, api, eid in (
                        ("cam", "camera_proxy", f"camera.{pfx}_camera"),
                        ("cover", "image_proxy", f"image.{pfx}_cover_image")):
                    try:
                        got[(p["key"], kind)] = ha_get(f"/api/{api}/{eid}")
                    except Exception:
                        pass
            if got:
                with MEDIA_LOCK:
                    MEDIA.update(got)
        except Exception:
            pass
        time.sleep(MEDIA_SECONDS)

def load_sample():
    with open(os.path.join(HERE, "sample_data.json"), "r", encoding="utf-8") as f:
        data = json.load(f)
    now = int(time.time())
    detail = data["printer_detail"]
    detail["updated"] = now
    with STATE_LOCK:
        STATE["updated"] = now
        STATE["printer_detail"] = detail

def placeholder(kind):
    name = "camera-placeholder.png" if kind == "cam" else "cover-placeholder.png"
    with open(os.path.join(ASSETS, name), "rb") as f:
        return f.read()

# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------
# Layout per printer: header -> hero image with four callout bubbles
# hanging over its corners -> AMS bar with spool art in each tray's real
# reported colour -> progress band -> current job / printer / camera
# cards. On wide screens two printers sit side by side; below 1200 px
# the page stacks. The bubbles deliberately duplicate data that also
# appears in the cards below: the hero is the glanceable view, the
# cards are the detail view.

PAGE_HTML = r'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Printers</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:'Segoe UI',system-ui,-apple-system,sans-serif;color:#dceaff;
 background:linear-gradient(160deg,#0a1f45 0%,#050f2a 55%,#03081c 100%);background-attachment:fixed;min-height:100vh}
.wrap{max-width:1560px;margin:0 auto;padding:16px 18px 26px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:14px;flex-wrap:wrap;
 border-bottom:1px solid rgba(94,231,255,.25);padding-bottom:10px}
h1{font-size:clamp(22px,2.6vw,34px);letter-spacing:.14em;margin:0;color:#fff;font-weight:800}
h1 span{color:#5ee7ff}
.sub{color:#8fb8e8;font-size:13px;margin-top:3px}
.panel{border:1px solid rgba(94,231,255,.4);border-radius:14px;padding:14px 16px;margin:14px 0;
 background:linear-gradient(165deg,rgba(11,38,92,.88),rgba(4,16,44,.92));box-shadow:0 0 16px rgba(60,160,255,.14)}
.foot{color:#7d9cc4;font-size:12px;margin-top:16px;line-height:1.5}
#stale{display:none;background:linear-gradient(90deg,rgba(180,32,32,.92),rgba(105,12,12,.92));
 border:1px solid #ff9b9b;border-radius:12px;padding:10px 16px;margin-top:8px;font-weight:700;
 text-align:center;box-shadow:0 0 22px rgba(255,70,70,.45)}
.pdstale{background:linear-gradient(90deg,rgba(180,120,20,.92),rgba(120,70,8,.92));
 border:1px solid #ffd29b;border-radius:12px;padding:10px 16px;margin-top:10px;font-weight:700;
 text-align:center;color:#fff;box-shadow:0 0 22px rgba(255,170,60,.35)}
.note{color:#8fb8e8;font-size:13px}
.phead{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
h2.pname{font-family:'Segoe UI',sans-serif;font-size:clamp(16px,1.2vw + 10px,22px);font-weight:700;letter-spacing:.1em;text-transform:lowercase;color:#bfe2ff;text-shadow:0 0 10px rgba(47,155,255,.65),0 1px 3px rgba(0,0,0,.7)}
.bambu-ico{display:inline-block;width:20px;height:20px;margin-left:8px;vertical-align:-3px;filter:drop-shadow(0 0 5px rgba(0,174,66,.55))}
.pmeta{color:#8fb8e8;font-size:12.5px}
.halink{color:#5ee7ff;text-decoration:none}
.halink:hover{color:#fff}
.haico{display:inline-flex;vertical-align:-4px;margin-left:9px}
.haico svg{width:19px;height:19px;display:block}
.haico:hover{filter:brightness(1.3)}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#5b6b82;box-shadow:0 0 6px #5b6b82;vertical-align:middle;margin-right:6px}
.dot.up{background:#39e6a3;box-shadow:0 0 9px #39e6a3}
.dot.down{background:#ff5470;box-shadow:0 0 9px #ff5470}
.herostage{position:relative;width:fit-content;max-width:100%;margin:12px auto 2px}
.hero{display:block;width:min(420px,88vw);height:auto;filter:drop-shadow(0 10px 22px rgba(0,0,0,.5)) drop-shadow(0 0 16px rgba(94,231,255,.28))}
.bubble{position:absolute;background:rgba(9,15,29,.78);border:1px solid rgba(160,200,255,.20);border-radius:14px;padding:8px 14px;box-shadow:0 4px 14px rgba(0,0,0,.35)}
.bubble.tl{top:23%;left:-6.7%}
.bubble.tr{top:23%;right:-6.7%}
.bubble.bl{bottom:26%;left:-6.7%}
.bubble.br{bottom:26%;right:-6.7%}
.bval{color:#fff;font-weight:700;font-size:15px;line-height:1.2;white-space:nowrap}
.bsub{color:#a7b4c6;font-size:12px;margin-top:1px;white-space:nowrap}
@media (max-width:700px){.bubble{padding:6px 10px}.bval{font-size:12.5px}.bsub{font-size:10.5px}.bubble.tl,.bubble.bl{left:-6px}.bubble.tr,.bubble.br{right:-6px}}
.band{display:flex;gap:18px;align-items:center;margin:12px 0 4px}
.big{font-size:clamp(34px,3.4vw,52px);font-weight:800;color:#fff;letter-spacing:.02em}
.big small{font-size:.45em;color:#a8cdf5}
.bandinfo{flex:1;min-width:260px}
.statusline{display:flex;gap:12px;align-items:center;flex-wrap:wrap;font-size:13px;color:#a9cbf5}
.pill{background:#39e6a3;color:#04122b;font-weight:700;border-radius:999px;padding:3px 12px;font-size:12.5px;text-transform:lowercase}
.stage{color:#dceaff}
.taskname{font-size:15px;font-weight:700;color:#fff;margin-top:2px}
.prog{height:14px;background:rgba(10,30,70,.85);border-radius:7px;overflow:hidden;margin:8px 0}
.prog i{display:block;height:100%;background:linear-gradient(90deg,#2f9bff,#39e6a3)}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:12px;margin-top:10px}
.kcard{border:1px solid rgba(94,231,255,.55);border-radius:12px;padding:11px 13px;background:linear-gradient(160deg,rgba(13,48,110,.93),rgba(5,20,55,.95));box-shadow:0 0 12px rgba(60,160,255,.18)}
.kcard h3,.amshead h3{font-family:'Segoe UI',sans-serif;font-weight:700;letter-spacing:.1em;text-transform:lowercase;color:#bfe2ff;font-size:14px;margin-bottom:8px;text-shadow:0 0 8px rgba(47,155,255,.5)}
.kv{display:flex;justify-content:space-between;gap:14px;font-size:12.5px;padding:5px 0;border-bottom:1px solid rgba(34,211,238,.13)}
.kv span{color:#8fb8e8}
.kv b{color:#fff;font-weight:600;text-align:right;overflow-wrap:anywhere}
.kv b.warn{color:#ffc442}
.jobrow{display:flex;gap:12px;align-items:flex-start}
.cover{width:84px;height:84px;border-radius:8px;background:rgba(244,247,251,.92);padding:4px;object-fit:contain}
.kvwrap{flex:1;min-width:0}
.cam{width:100%;height:auto;display:block;border-radius:8px}
.cap{color:#8fb8e8;font-size:11.5px;margin-top:7px;line-height:1.45}
.amsbar{margin-top:12px;border:1px solid rgba(94,231,255,.55);border-radius:12px;padding:11px 13px;background:linear-gradient(160deg,rgba(13,48,110,.93),rgba(5,20,55,.95));box-shadow:0 0 12px rgba(60,160,255,.18)}
.amshead{display:flex;gap:14px;align-items:baseline;flex-wrap:wrap}
.amshead h3{margin-bottom:0}
.amsmeta{color:#9dbfe8;font-size:12.5px}
.trays{display:flex;justify-content:center;align-items:stretch;flex-wrap:wrap;margin-top:10px}
.amsgroup{display:flex;gap:10px;flex-wrap:wrap;justify-content:center}
.extwrap{display:flex;margin-left:24px;padding-left:24px;border-left:1px solid rgba(94,231,255,.25)}
.tray.ext{background:rgba(30,70,150,.32);border:1px dashed rgba(94,231,255,.45)}
.tray.ext .tslot{display:inline-block;color:#d8efff;font-weight:700;font-size:10.5px;letter-spacing:.09em;text-transform:uppercase;background:rgba(94,231,255,.14);border-radius:999px;padding:1px 8px;margin-top:4px}
.tray{flex:1 1 120px;max-width:170px;text-align:center;border:1px solid rgba(94,231,255,.3);border-radius:12px;padding:10px 6px 8px;background:rgba(5,20,55,.5);position:relative}
.tray.active{border-color:#5ee7ff;box-shadow:0 0 16px rgba(94,231,255,.55)}
.spoolwrap{margin:0 auto 5px;line-height:0}
.spoolimg{width:126px;height:126px;margin:0 auto;background-size:contain;background-repeat:no-repeat;background-position:center}
.spoolimg-blue{background-image:url("/assets/spool-blue.png")}
.spoolimg-yellow{background-image:url("/assets/spool-yellow.png")}
.spoolimg-black{background-image:url("/assets/spool-black.png")}
.spoolimg-white{background-image:url("/assets/spool-white.png")}
.spoolimg-red{background-image:url("/assets/spool-red.png")}
.spoolimg-gray{background-image:url("/assets/spool-gray.png")}
.tray.active .spoolimg{filter:drop-shadow(0 0 7px var(--tc)) drop-shadow(0 0 18px var(--tc))}
.spoolempty{width:104px;height:104px;margin:11px auto;border-radius:50%;border:2px dashed rgba(160,190,230,.45);background:radial-gradient(circle at 50% 50%,#0a1c3f 0 16%,rgba(90,110,140,.35) 17% 100%)}
.tname{font-size:12.5px;font-weight:700;color:#fff;line-height:1.25}
.tslot{font-size:11px;color:#8fb8e8;margin-top:2px;font-variant-numeric:tabular-nums}
.activetag{position:absolute;top:6px;right:6px;background:#5ee7ff;color:#04122b;font-size:10px;font-weight:800;border-radius:999px;padding:2px 8px;text-transform:uppercase;letter-spacing:.06em}
@media (min-width:1200px){
#sections{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:start}
#sections>.panel{margin-top:0;margin-bottom:0}
.hero{width:min(320px,80vw)}
.bubble{padding:6px 11px}
.bval{font-size:13.5px}
.bsub{font-size:11px}
.cols{grid-template-columns:1fr}
.bandinfo{min-width:0}
.trays{flex-wrap:nowrap}
.amsgroup{flex:1 1 auto;min-width:0;flex-wrap:nowrap}
.extwrap{flex:0 0 auto;margin-left:14px;padding-left:14px}
.tray{flex:1 1 0;min-width:0;max-width:150px;padding:8px 4px 7px}
.spoolimg{width:min(100px,100%);height:auto;aspect-ratio:1/1}
.spoolempty{width:78px;height:78px}
.tname{font-size:11.5px}
}
</style></head><body><div class="wrap">
<header>
 <div><h1>3D <span>PRINTERS</span></h1><div class="sub">Bambu Lab printers · via Home Assistant · <span id="updated">loading…</span></div></div>
</header>
<div id="stale" role="alert"></div>
<div id="pdstale"></div>
<div id="sections"><div class="panel"><div class="note">Loading printer data…</div></div></div>
<div class="foot">Live from Home Assistant on a 10 s poll; camera stills refresh about every minute. Remaining filament % is not reported by these printers (remain −1 on every tray), so spools show filament and colour only.</div>
</div>
<script>
const $=id=>document.getElementById(id);
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
let lastOk=0;const loadTime=Date.now();
function checkStale(){const el=$('stale');if(!el)return;const now=Date.now();
 if(now-(lastOk||loadTime)>20000){el.style.display='block';
  el.textContent=lastOk?('⚠ DATA STALE — last update '+new Date(lastOk).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'})+', retrying…')
   :'⚠ DATA STALE — no data yet, retrying…'}
 else el.style.display='none'}
setInterval(checkStale,1000);checkStale();
const BAMBU='<svg class="bambu-ico" viewBox="0 0 24 24" fill="#00AE42" role="img" aria-label="Bambu Lab printer"><path d="M12.662 24V8.959l8.535 3.369V24zm-9.859-.003v-7.521l8.534-3.371-.001 10.892zM2.803 0h8.533l.001 11.672-8.534 3.369zm9.859 0h8.535v10.892l-8.535-3.371z"/></svg>';
const HAICO='<svg viewBox="0 0 24 24" fill="#03A9F4" aria-hidden="true"><path d="M12 3l9 8h-3v9a1 1 0 0 1-1 1h-4v-6h-2v6H7a1 1 0 0 1-1-1v-9H3z"/></svg>';
const SPOOLV={'#2850E0':'blue','#FFF144':'yellow','#161616':'black','#FFFFFF':'white','#F72323':'red','#898989':'gray'};
function dash(v){return (v==null||v==='')?'—':v}
function fmtT(v){if(v==null)return'—';const f=Number(v);if(isNaN(f))return String(v);return f===Math.floor(f)?String(Math.floor(f)):String(f)}
function fmtH(v){if(v==null)return'—';return v?(Number(v).toFixed(1)+' h'):'0 h'}
function fmtStart(iso){if(!iso)return'—';const d=new Date(iso);return isNaN(d)?String(iso):d.toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}
function spoolImg(color){const v=SPOOLV[String(color||'').toUpperCase()]||'gray';
 return '<div class="spoolimg spoolimg-'+v+'" style="--tc:'+esc(color||'#888888')+'" role="img" aria-label="filament spool, colour '+esc(color||'')+'"></div>'}
function trayTile(t){
 const tag=t.active?'<span class="activetag">active</span>':'';
 if(t.empty)return '<div class="tray'+(t.active?' active':'')+' empty"><div class="spoolwrap"><div class="spoolempty"></div></div><div class="tname">empty</div><div class="tslot">tray '+t.n+'</div>'+tag+'</div>';
 return '<div class="tray'+(t.active?' active':'')+'"><div class="spoolwrap">'+spoolImg(t.color)+'</div><div class="tname">'+esc(dash(t.name))+'</div><div class="tslot">tray '+t.n+' · '+esc(t.color||'')+'</div>'+tag+'</div>'}
function section(p,mb,haUrl){
 const d=p.detail||{};
 const ams=d.ams||{trays:[],ext:{}};
 const trays=(ams.trays||[]).map(trayTile).join('');
 const ext=ams.ext||{};
 const extTile='<div class="tray ext"><div class="spoolwrap">'+spoolImg(ext.color)+'</div><div class="tname">'+esc(dash(ext.name))+'</div><div class="tslot">external spool</div>'+(ext.active?'<span class="activetag">active</span>':'')+'</div>';
 const pct=d.progress==null?'—':String(Math.floor(d.progress));
 const barw=d.progress==null?0:d.progress;
 const objs=(d.objects&&d.objects.length)?(d.objects.length+' object'+(d.objects.length!==1?'s':'')+' · '+d.objects.join(', ')):'—';
 const hms=(d.hms==null||d.hms==='off')?'OK':(d.hms_count+' active');
 const perr=(d.print_error==null||d.print_error==='off')?'OK':'ERROR';
 const fw=d.firmware==='on'?'update available':'current';
 const sdcls=(d.sd&&d.sd!=='normal')?'warn':'';
 const haLink=haUrl?(' <a class="haico" href="'+esc(haUrl)+'" target="_blank" rel="noopener" title="Open in Home Assistant" aria-label="Open in Home Assistant">'+HAICO+'</a>'):'';
 return '<section class="panel printer">'
 +'<div class="phead"><h2 class="pname">'+esc(p.name)+BAMBU+'</h2>'
 +'<div class="pmeta"><span class="dot '+(d.online?'up':'down')+'"></span>'+(d.online?'online':'offline')+' · '+esc(p.model||'')+haLink+'</div></div>'
 +'<div class="herostage"><img class="hero" src="/assets/p1s-hero.png" alt="Bambu Lab P1S with AMS">'
 +'<div class="bubble tl"><div class="bval">Hotend '+fmtT(d.nozzle)+' °C</div><div class="bsub">Target '+fmtT(d.nozzle_t)+' °C</div></div>'
 +'<div class="bubble tr"><div class="bval">Active filament: '+esc(dash(d.active_filament))+'</div></div>'
 +'<div class="bubble bl"><div class="bval">AMS '+fmtT(ams.humidity)+'%</div><div class="bsub">AMS '+fmtT(ams.temp)+' °C</div></div>'
 +'<div class="bubble br"><div class="bval">Heatbed '+fmtT(d.bed)+' °C</div><div class="bsub">Target '+fmtT(d.bed_t)+' °C</div></div></div>'
 +'<div class="amsbar"><div class="amshead"><h3>ams 1</h3><span class="amsmeta">status '+esc(dash(ams.status))+' · '+fmtT(ams.temp)+' °C · humidity '+fmtT(ams.humidity)+'%</span></div>'
 +'<div class="trays"><div class="amsgroup">'+trays+'</div><div class="extwrap">'+extTile+'</div></div>'
 +'<div class="cap">remaining % is not reported by these printers (remain −1 on every tray), so spools show filament and colour only. the tray in use glows in its own colour, with the cyan border and an “active” tag, while a print runs.</div></div>'
 +'<div class="band"><div class="big">'+pct+'<small>%</small></div><div class="bandinfo">'
 +'<div class="statusline"><span class="pill">'+esc(dash(d.status))+'</span><span class="stage">'+esc(dash(d.stage))+'</span><span class="layer">layer '+fmtT(d.layer)+' / '+fmtT(d.layers)+'</span><span class="layer">remaining '+fmtH(d.remaining_h)+'</span></div>'
 +'<div class="prog"><i style="width:'+barw+'%"></i></div><div class="taskname">'+esc(dash(d.task))+'</div></div></div>'
 +'<div class="cols">'
 +'<div class="kcard"><h3>current job</h3><div class="jobrow"><img class="cover" src="/printers-cover/'+p.key+'.png?v='+mb+'" alt="Model cover image"><div class="kvwrap">'
 +'<div class="kv"><span>Task</span><b>'+esc(dash(d.task))+'</b></div>'
 +'<div class="kv"><span>Gcode file</span><b>'+esc(dash(d.gcode))+'</b></div>'
 +'<div class="kv"><span>Started</span><b>'+esc(fmtStart(d.start_time))+'</b></div>'
 +'<div class="kv"><span>Objects</span><b>'+esc(objs)+'</b></div></div></div>'
 +'<div class="kv"><span>Print weight</span><b>'+esc(dash(d.weight))+' g</b></div>'
 +'<div class="kv"><span>Filament used</span><b>'+esc(dash(d.length))+' m</b></div>'
 +'<div class="kv"><span>Speed profile</span><b>'+esc(dash(d.speed))+'</b></div>'
 +'<div class="kv"><span>Bed type</span><b>'+esc(dash(d.bed_type))+'</b></div></div>'
 +'<div class="kcard"><h3>printer</h3>'
 +'<div class="kv"><span>Nozzle</span><b>'+fmtT(d.nozzle)+'° / '+fmtT(d.nozzle_t)+'° target</b></div>'
 +'<div class="kv"><span>Bed</span><b>'+fmtT(d.bed)+'° / '+fmtT(d.bed_t)+'° target</b></div>'
 +'<div class="kv"><span>Nozzle fitted</span><b>'+esc(dash(d.nozzle_size))+' mm · '+esc(dash(d.nozzle_type))+'</b></div>'
 +'<div class="kv"><span>Chamber light</span><b>'+esc(dash(d.light))+'</b></div>'
 +'<div class="kv"><span>Timelapse</span><b>'+esc(dash(d.timelapse))+'</b></div>'
 +'<div class="kv"><span>Total usage</span><b>'+esc(dash(d.usage))+' h</b></div>'
 +'<div class="kv"><span>SD card</span><b class="'+sdcls+'">'+esc(dash(d.sd))+'</b></div>'
 +'<div class="kv"><span>HMS errors</span><b>'+esc(hms)+'</b></div>'
 +'<div class="kv"><span>Print error</span><b>'+esc(perr)+'</b></div>'
 +'<div class="kv"><span>Firmware</span><b>'+esc(fw)+'</b></div>'
 +'<div class="kv"><span>MQTT mode</span><b>'+esc(dash(d.mqtt))+'</b></div>'
 +'<div class="kv"><span>Last timelapse</span><b>'+esc(dash(d.last_timelapse))+'</b></div></div>'
 +'<div class="kcard campanel"><h3>camera</h3><img class="cam" src="/printers-cam/'+p.key+'.jpg?v='+mb+'" alt="chamber camera snapshot">'
 +'<div class="cap">live still via the home assistant camera proxy, refreshed about every minute. the print snapshot image is unavailable on these printers (snapshot interval 0), so the camera still is used instead.</div></div>'
 +'</div></section>'}
async function poll(){
 try{
  const r=await fetch('/api/data',{cache:'no-store'});if(!r.ok)throw new Error(r.status);
  const D=await r.json();lastOk=Date.now();checkStale();
  const pd=D.printer_detail||{};
  $('updated').textContent=D.updated?('updated '+new Date(D.updated*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'})):'';
  $('pdstale').innerHTML=pd.stale?'<div class="pdstale">⚠ Home Assistant unreachable — showing last known printer data</div>':'';
  if(pd.printers&&pd.printers.length){
   const mb=Math.floor(Date.now()/60000);
   $('sections').innerHTML=pd.printers.map(p=>section(p,mb,pd.ha_dashboard_url)).join('');
  }
 }catch(e){checkStale()}
}
poll();setInterval(poll,10000);
</script></body></html>
'''

# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

ASSET_FILES = {
    "p1s-hero.png": "p1s-hero-alpha.png",
    "spool-blue.png": "spool-blue.png", "spool-yellow.png": "spool-yellow.png",
    "spool-black.png": "spool-black.png", "spool-white.png": "spool-white.png",
    "spool-red.png": "spool-red.png", "spool-gray.png": "spool-gray.png",
}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype, cache="no-cache"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/printers", "/printers/"):
            self._send(200, PAGE_HTML.encode(), "text/html; charset=utf-8")
            return
        if path == "/api/data":
            with STATE_LOCK:
                body = json.dumps(STATE).encode()
            self._send(200, body, "application/json", "no-store")
            return
        if path.startswith("/assets/"):
            name = path.removeprefix("/assets/")
            fname = ASSET_FILES.get(name)
            if fname is None:
                self._send(404, b"", "text/plain")
                return
            try:
                with open(os.path.join(ASSETS, fname), "rb") as f:
                    body = f.read()
            except Exception:
                self._send(404, b"", "text/plain")
                return
            self._send(200, body, "image/png", "public, max-age=86400")
            return
        if path.startswith("/printers-cam/") or path.startswith("/printers-cover/"):
            kind = "cam" if path.startswith("/printers-cam/") else "cover"
            key = path.rsplit("/", 1)[-1].split(".")[0]
            with MEDIA_LOCK:
                body = MEDIA.get((key, kind))
            if body is None:
                # Sample mode, or HA has not delivered a still yet: show
                # the placeholder rather than a broken image.
                body = placeholder(kind)
            self._send(200, body, "image/jpeg" if kind == "cam" else "image/png")
            return
        self._send(404, b"not found", "text/plain")

def main():
    ap = argparse.ArgumentParser(description="Standalone Bambu printers page")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    if HA_MODE:
        threading.Thread(target=poll_loop, daemon=True).start()
        threading.Thread(target=media_loop, daemon=True).start()
        print(f"Home Assistant mode: polling {HA_URL} for {len(PRINTERS)} printer(s)")
    else:
        load_sample()
        print("Sample mode: serving sample_data.json "
              "(set config.json + HA_TOKEN for live Home Assistant data)")
    print(f"Printers page on http://{args.host}:{args.port}/")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()

if __name__ == "__main__":
    main()

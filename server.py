"""Situation Desk - serveur (version en ligne).

Sert la page index.html et les routes /api/news, /api/traffic, /api/live, /api/space.
Aucune dépendance : bibliothèque standard Python uniquement.

En ligne : l'hébergeur fournit le port dans la variable PORT.
En local : python server.py   puis   http://localhost:8000
"""

import gzip
import html
import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", 8000))
CACHE_SECONDS = 60          # les flux ne sont pas re-téléchargés plus d'une fois par minute
MAX_ITEMS = 80

# Ajoute ou retire des sources ici.
FEEDS = [
    {"id": "franceinfo", "name": "franceinfo", "url": "https://www.francetvinfo.fr/titres.rss"},
    {"id": "lemonde",    "name": "Le Monde",   "url": "https://www.lemonde.fr/rss/en_continu.xml"},
    {"id": "bfmtv",      "name": "BFMTV",      "url": "https://www.bfmtv.com/rss/news-24-7/"},
    {"id": "france24",   "name": "France 24",  "url": "https://www.france24.com/fr/rss"},
]

# Événements routiers Bison Futé (DATEX II), réseau routier national non concédé.
# La première adresse est le flux temps réel publié sur data.gouv.fr, la seconde un secours (agrégat horaire).
TRAFFIC_URLS = [
    "https://www.data.gouv.fr/api/1/datasets/r/d16c8cb6-0123-44e7-b8b1-f99fc6a59497",
    "http://tipi.bison-fute.gouv.fr/bison-fute-ouvert/publicationsDIR/Evenementiel-DIR/grt/RRN/content.xml",
]
TRAFFIC_CACHE_SECONDS = 120
TRAFFIC_RETRY_SECONDS = 60

USER_AGENT ="Mozilla/5.0 (SituationDesk; lecteur RSS personnel)"
TAG_RE = re.compile(r"<[^>]+>")

_cache = {"time": 0.0, "payload": None}
_lock = threading.Lock()


def _clean(text):
    if not text:
        return ""
    return " ".join(html.unescape(TAG_RE.sub("", text)).split())


def _local(tag):
    """Nom de balise sans espace de noms : '{http://...}entry' -> 'entry'."""
    return tag.rsplit("}", 1)[-1]


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _parse_date(value):
    if not value:
        return None
    value = value.strip()
    try:
        d = parsedate_to_datetime(value)          # format RSS : "Fri, 20 Nov 2026 15:42:00 +0100"
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))  # format Atom / ISO
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def fetch_feed(feed):
    req = urllib.request.Request(feed["url"], headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=8) as resp:
        root = ET.fromstring(resp.read())

    items = []
    for el in root.iter():
        kind = _local(el.tag)
        if kind not in ("item", "entry"):
            continue
        title_el = _child(el, "title")
        title = _clean(title_el.text if title_el is not None else "")
        if not title:
            continue

        link = ""
        link_el = _child(el, "link")
        if link_el is not None:
            link = (link_el.text or link_el.get("href") or "").strip()
            if not link.startswith(("http://", "https://")):
                link = ""

        date = None
        for name in ("pubDate", "published", "updated", "date"):
            d_el = _child(el, name)
            if d_el is not None:
                date = _parse_date(d_el.text)
                if date:
                    break

        items.append({
            "source": feed["id"],
            "title": title,
            "link": link,
            "date": date.isoformat() if date else None,
        })
    return items


def build_payload():
    sources, items = [], []

    def run(feed):
        try:
            return feed, fetch_feed(feed), None
        except Exception as exc:  # une source en panne ne bloque pas les autres
            return feed, [], f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
        for feed, feed_items, error in pool.map(run, FEEDS):
            sources.append({
                "id": feed["id"], "name": feed["name"],
                "ok": error is None, "count": len(feed_items), "error": error,
            })
            items.extend(feed_items)

    # Dédoublonne par lien, trie du plus récent au plus ancien.
    seen, unique = set(), []
    for it in items:
        key = it["link"] or it["title"]
        if key in seen:
            continue
        seen.add(key)
        unique.append(it)
    unique.sort(key=lambda it: it["date"] or "", reverse=True)

    return {
        "updated": datetime.now(timezone.utc).isoformat(),
        "sources": sources,
        "items": unique[:MAX_ITEMS],
    }


def get_news():
    with _lock:
        if _cache["payload"] is None or time.time() - _cache["time"] > CACHE_SECONDS:
            _cache["payload"] = build_payload()
            _cache["time"] = time.time()
        return _cache["payload"]


# ---------------------------------------------------------------------------
# Circulation : lecture du flux DATEX II
# ---------------------------------------------------------------------------

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"

SUBTYPE_TAGS = (
    "abnormalTrafficType", "accidentType", "roadMaintenanceType", "constructionWorkType",
    "reroutingManagementType", "roadOrCarriagewayOrLaneManagementType", "obstructionType",
    "vehicleObstructionType", "animalPresenceType", "environmentalObstructionType",
    "poorEnvironmentType", "nonWeatherRelatedRoadConditionType", "weatherRelatedRoadConditionType",
    "trafficConstrictionType", "networkManagementType",
)
SUBTYPE_FR = {
    "stationaryTraffic": "Circulation à l'arrêt", "queuingTraffic": "Bouchon",
    "slowTraffic": "Ralentissement", "heavyTraffic": "Trafic dense",
    "roadClosed": "Route fermée", "laneClosures": "Voies fermées", "carriagewayClosures": "Chaussée fermée",
    "singleAlternateLineTraffic": "Circulation alternée", "contraflow": "Basculement de chaussée",
    "narrowLanes": "Voies rétrécies", "roadworks": "Travaux", "maintenanceWork": "Entretien",
    "resurfacingWork": "Réfection de chaussée", "roadMarkingWork": "Marquage",
    "rerouting": "Déviation", "doNotFollowDiversionSigns": "Déviation",
    "flooding": "Inondation", "fallenTrees": "Arbres tombés", "rockfalls": "Chute de pierres",
    "snowOnTheRoad": "Neige sur la chaussée", "iceOnRoad": "Verglas", "fog": "Brouillard",
    "brokenDownVehicle": "Véhicule en panne", "vehicleOnFire": "Véhicule en feu",
    "objectOnTheRoad": "Objet sur la chaussée", "animalsOnTheRoad": "Animaux sur la chaussée",
    "peopleOnRoadway": "Personnes sur la chaussée", "vehicleOnWrongCarriageway": "Véhicule à contresens",
}


def traffic_category(xsi_type):
    t = xsi_type.lower()
    if t == "accident":
        return "accident"
    if t == "abnormaltraffic":
        return "bouchon"
    if "rerouting" in t:
        return "deviation"
    if "works" in t or "roadworks" in t:
        return "travaux"
    if "management" in t:
        return "restriction"
    if "obstruction" in t or "animal" in t:
        return "obstacle"
    if "condition" in t or "environment" in t or "weather" in t:
        return "conditions"
    return "autre"


def _texts(el, names):
    return [c.text.strip() for c in el.iter() if _local(c.tag) in names and c.text and c.text.strip()]


def _first(el, names):
    found = _texts(el, names)
    return found[0] if found else ""


def _coords(el):
    pts = []
    for node in el.iter():
        kids = {_local(c.tag): c.text for c in node}
        if kids.get("latitude") and kids.get("longitude"):
            try:
                p = [round(float(kids["latitude"]), 5), round(float(kids["longitude"]), 5)]
            except ValueError:
                continue
            if p not in pts:
                pts.append(p)
    return pts


def _comments(el):
    out = []
    for c in el.iter():
        if _local(c.tag) in ("generalPublicComment", "nonGeneralPublicComment"):
            for v in c.iter():
                if _local(v.tag) == "value" and v.text and v.text.strip():
                    txt = _clean(v.text)
                    if txt not in out:
                        out.append(txt)
    return out


def parse_datex(raw):
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    events = []
    # Lecture au fil de l'eau : chaque situation est libérée après usage,
    # car la mémoire d'un hébergement gratuit est limitée.
    for _, sit in ET.iterparse(io.BytesIO(raw), events=("end",)):
        if _local(sit.tag) != "situation":
            continue
        severity = _first(sit, ("overallSeverity",))
        for rec in sit:
            if _local(rec.tag) != "situationRecord":
                continue
            xsi_type = (rec.get(XSI_TYPE) or "").split(":")[-1]
            pts = _coords(rec)
            if not pts:
                continue
            sub = _first(rec, SUBTYPE_TAGS)
            start = _parse_date(_first(rec, ("overallStartTime",)))
            end = _parse_date(_first(rec, ("overallEndTime",)))
            created = _parse_date(_first(rec, ("situationRecordCreationTime",)))
            events.append({
                "id": rec.get("id") or sit.get("id") or str(len(events)),
                "type": xsi_type,
                "category": traffic_category(xsi_type),
                "label": SUBTYPE_FR.get(sub, ""),
                "road": _first(rec, ("roadNumber", "roadName", "roadIdentifier")),
                "comment": " · ".join(_comments(rec))[:600],
                "severity": severity,
                "status": _first(rec, ("validityStatus",)),
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "created": created.isoformat() if created else None,
                "points": pts[:40],
            })
        sit.clear()
    return events


_traffic_cache = {"time": 0.0, "payload": None}
_traffic_lock = threading.Lock()


def build_traffic():
    errors = []
    for url in TRAFFIC_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            events = parse_datex(raw)
            return {
                "updated": datetime.now(timezone.utc).isoformat(),
                "source": url, "ok": True, "count": len(events), "events": events,
            }
        except Exception as exc:
            errors.append(f"{url} -> {type(exc).__name__}: {exc}")
    return {"updated": datetime.now(timezone.utc).isoformat(), "ok": False,
            "count": 0, "events": [], "errors": errors}


def get_traffic():
    with _traffic_lock:
        if time.time() >= _traffic_cache["time"]:
            payload, old = build_traffic(), _traffic_cache["payload"]
            # Panne passagère : on garde les dernières données valides, et on réessaie une minute plus tard.
            if payload["ok"] or old is None or not old["ok"]:
                _traffic_cache["payload"] = payload
            _traffic_cache["time"] = time.time() + (TRAFFIC_CACHE_SECONDS if payload["ok"] else TRAFFIC_RETRY_SECONDS)
        return _traffic_cache["payload"]


# ---------------------------------------------------------------------------
# Direct YouTube : trouve l'identifiant de la vidéo en direct d'une chaîne
# ---------------------------------------------------------------------------

LIVE_CACHE_SECONDS = 600
# Seules ces chaînes sont acceptées. Si tu en ajoutes une dans index.html, ajoute-la aussi ici.
LIVE_HANDLES = {"BFMTV", "franceinfo"}
CANON_RE = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})"')
_live_cache = {}
_live_lock = threading.Lock()


def find_live(handle):
    hit = _live_cache.get(handle)
    if hit and time.time() - hit[0] < LIVE_CACHE_SECONDS:
        return hit[1]
    req = urllib.request.Request(
        f"https://www.youtube.com/@{handle}/live",
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Accept-Language": "fr-FR,fr;q=0.9",
            # Refus des cookies non essentiels : évite la page de consentement YouTube.
            "Cookie": "SOCS=CAI",
        },
    )
    result = {"handle": handle, "videoId": None, "live": False}
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8", "replace")
        m = CANON_RE.search(page)
        if m:
            result["videoId"] = m.group(1)
            result["live"] = '"isLive":true' in page
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    _live_cache[handle] = (time.time(), result)
    return result


# ---------------------------------------------------------------------------
# Recherche de directs YouTube intégrables (utilisée pour la vidéo de l'ISS)
# ---------------------------------------------------------------------------

# Direct vidéo de l'ISS : les flux officiels de la NASA d'abord, puis une recherche.
SPACE_CAM = {"id": "iss", "city": "ISS", "country": "Station spatiale internationale", "tz": "UTC",
             "query": "ISS live earth from space", "keywords": ["iss", "space station", "station spatiale"],
             "pins": ["ROboUHfPUrU", "M3HKLzjvKPc", "fO9e9jnhYK8", "OKQEMp2555A"]}
CAMS_CACHE_SECONDS = 3600
CAMS_RETRY_SECONDS = 600
CAMS_PER_CITY = 3          # nombre de webcams de rechange gardées par ville
YT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
    "Cookie": "SOCS=CAI",
}
SEARCH_ID_RE = re.compile(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"')
META_TITLE_RE = re.compile(r'<meta name="title" content="([^"]*)"')
_cams_cache = {}
_cams_lock = threading.Lock()


def _yt_get(url):
    req = urllib.request.Request(url, headers=YT_HEADERS)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return resp.read().decode("utf-8", "replace")


def _check_video(video_id):
    """Renvoie le titre si la vidéo est un direct intégrable, sinon None."""
    page = _yt_get(f"https://www.youtube.com/watch?v={video_id}")
    if '"playableInEmbed"' not in page or '"status":"LOGIN_REQUIRED"' in page:
        raise RuntimeError("YouTube refuse de répondre au serveur")
    if '"isLive":true' not in page or '"playableInEmbed":true' not in page:
        return None
    m = META_TITLE_RE.search(page)
    return html.unescape(m.group(1)) if m else ""


def _find_cams(cam, limit=CAMS_PER_CITY):
    found, errors, unchecked = [], [], []
    pins = list(cam.get("pins", [])) + ([cam["pin"]] if cam.get("pin") else [])
    candidates = list(pins)
    try:
        page = _yt_get("https://www.youtube.com/results?sp=EgJAAQ%3D%3D&search_query="
                       + urllib.parse.quote_plus(cam["query"]))
        for vid in SEARCH_ID_RE.findall(page):
            if vid not in candidates:
                candidates.append(vid)
    except Exception as exc:
        errors.append(f"recherche : {type(exc).__name__}: {exc}")

    keywords = [k.lower() for k in cam["keywords"]]
    for vid in candidates[:8]:
        if len(found) >= limit:
            break
        try:
            title = _check_video(vid)
        except Exception as exc:
            errors.append(f"{vid} : {type(exc).__name__}")
            if vid in pins:
                unchecked.append({"videoId": vid, "title": ""})
            continue
        if title is None:
            continue
        if vid not in pins and not any(k in title.lower() for k in keywords):
            continue
        found.append({"videoId": vid, "title": title})
    # YouTube bloque parfois les serveurs d'hébergeurs : dans ce cas on propose
    # les flux connus de la NASA sans avoir pu les vérifier.
    return found or unchecked[:limit], bool(found), errors


def _cam_entry(cam):
    per_city = 4
    hit = _cams_cache.get(cam["id"])
    if hit and time.time() < hit[0]:
        return hit[1]
    found, checked, errors = _find_cams(cam, per_city)
    entry = {k: cam[k] for k in ("id", "city", "country", "tz")}
    entry.update({"streams": found, "query": cam["query"]})
    if not found:
        entry["errors"] = errors[:3]
    ttl = CAMS_CACHE_SECONDS if checked else CAMS_RETRY_SECONDS
    _cams_cache[cam["id"]] = (time.time() + ttl, entry)
    return entry


# ---------------------------------------------------------------------------
# Serveur web : seules les adresses listées ici répondent, aucun autre fichier n'est exposé
# ---------------------------------------------------------------------------

INDEX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")


def route(path, query):
    """Renvoie (statut, type de contenu, corps, cache)."""
    if path in ("/", "/index.html"):
        with open(INDEX_PATH, "rb") as f:
            return 200, "text/html; charset=utf-8", f.read(), "no-cache"
    if path == "/healthz":
        return 200, "text/plain; charset=utf-8", b"ok", "no-store"

    status = 200
    if path == "/api/news":
        data = get_news()
    elif path == "/api/traffic":
        data = get_traffic()
    elif path == "/api/space":
        with _cams_lock:
            data = _cam_entry(SPACE_CAM)
    elif path == "/api/live":
        handle = urllib.parse.parse_qs(query).get("handle", [""])[0]
        if handle in LIVE_HANDLES:
            with _live_lock:
                data = find_live(handle)
        else:
            status, data = 400, {"error": "chaîne inconnue"}
    else:
        status, data = 404, {"error": "introuvable"}
    return status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"), "no-store"


class Handler(BaseHTTPRequestHandler):
    timeout = 30        # coupe les connexions qui n'envoient rien

    def do_GET(self):
        path, _, query = self.path.partition("?")
        status, ctype, body, cache = route(path, query)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Vary", "Accept-Encoding")
        if len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 6)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, fmt, *args):
        # Moins de bruit dans les journaux : ni les appels à l'API, ni les contrôles de l'hébergeur.
        first = str(args[0] if args else "")
        if "/api/" not in first and "/healthz" not in first:
            super().log_message(fmt, *args)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("", PORT), Handler)
    print(f"Situation Desk : port {PORT}   (en local : http://localhost:{PORT})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")

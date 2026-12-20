"""Phone-friendly settings page served by the ticker on your home network.

Open http://<pi-name>.local:8080 in Safari, then Share -> Add to Home Screen.
Protected by WEB_PIN from settings.env. Uses only the Python standard library.
"""

import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

from flights import RADIUS_CHOICES
from tv import DEFAULT_TV_PAGES, MAP_RADII, TV_PAGE_NAMES, TV_PAGES, parse_home, parse_pages, parse_pan

log = logging.getLogger("ticker.web")

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
ICON_DIR = os.path.join(HERE, "icons")
TV_HTML = os.path.join(HERE, "tv.html")


def tv_page():
    """The TV dashboard page (tv.html, read each time so an update shows on reload)."""
    with open(TV_HTML, "rb") as fh:
        return fh.read()
AIRLINE_DIR = os.path.join(ICON_DIR, "airlines")
AIRLINE_RE = re.compile(r"[A-Z]{3}")
COMMON_AIRLINES = {  # ICAO -> (IATA, name): listed on the phone page from the start
    "AAL": ("AA", "American Airlines"), "UAL": ("UA", "United Airlines"), "DAL": ("DL", "Delta Air Lines"),
    "SWA": ("WN", "Southwest Airlines"), "ASA": ("AS", "Alaska Airlines"), "JBU": ("B6", "JetBlue"),
    "NKS": ("NK", "Spirit Airlines"), "FFT": ("F9", "Frontier Airlines"), "AAY": ("G4", "Allegiant Air"),
    "HAL": ("HA", "Hawaiian Airlines"), "FDX": ("FX", "FedEx"), "UPS": ("5X", "UPS Airlines"),
}
MAX_UPLOAD = 8 * 1024 * 1024
COIN_META = os.path.join(CACHE, "coins.json")

EDITABLE = {  # key -> validator returning the string to store
    "SYMBOLS": lambda v: _symbols(v),
    "LAYOUT": lambda v: _choice(v.strip().lower(), ("classic", "chart", "mix")),
    "TRANSITION": lambda v: _choice(v.strip().lower(), ("scroll", "slide", "none")),
    "BRIGHTNESS": lambda v: _int(v, 5, 100),
    "SLEEP": lambda v: _int(v, 2, 60),
    "DIM_HOURS": lambda v: _dim(v),
    "DIM_BRIGHTNESS": lambda v: _int(v, 1, 100),
    "CURRENCY": lambda v: _choice(v.strip().lower(), ("usd", "eur", "gbp", "cad", "aud", "jpy")),
    "REFRESH_RATE": lambda v: _refresh(v),
    "FEATURED": lambda v: _featured(v),
    "SCREENS": lambda v: _screens(v),
    "WEATHER_LAT": lambda v: _float(v, -90, 90),
    "WEATHER_LON": lambda v: _float(v, -180, 180),
    "WEATHER_PLACE": lambda v: _text(v, 60),
    "WEATHER_EXTRA": lambda v: _weather_extra(v),
    "TEMP_UNIT": lambda v: _choice(v.strip().upper(), ("F", "C")),
    "TIMEZONE": lambda v: _tz(v),
    "INDICES_SOURCE": lambda v: _choice(v.strip().lower(), ("coingecko", "yahoo")),
    "INDICES_VIEW": lambda v: _choice(v.strip().lower(), ("percent", "both")),
    "NEWS_FEEDS": lambda v: _feeds(v),
    "NEWS_GENERAL_FEEDS": lambda v: _feeds(v, allow_empty=True),
    "NEWS_POLITICS_FEEDS": lambda v: _feeds(v, allow_empty=True),
    "NEWS_POLITICS": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "NEWS_CRYPTO": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "NEWS_GENERAL": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "NEWS_PER_CYCLE": lambda v: _int(v, 1, 10),
    "NEWS_SPEED": lambda v: _choice(v.strip().lower(), ("slow", "normal", "fast")),
    "FOCUS": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "PORTFOLIO": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "PORTFOLIO_PRIVATE": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "PORTFOLIO_PCT": lambda v: _choice(v.strip().lower(), ("24h", "total")),
    "PORTFOLIO_HOLDINGS": lambda v: _holdings(v),
    "INDICES_STYLE": lambda v: _choice(v.strip().lower(), ("charts", "compact")),
    "LIST_VIEW": lambda v: _choice(v.strip().lower(), ("off", "5", "4")),
    "LIST_PAGE_SECONDS": lambda v: _int(v, 2, 60),
    "VIDEOS_CHANNELS": lambda v: _channels(v),
    "VIDEOS_PER_CYCLE": lambda v: _int(v, 1, 10),
    "ARCADE_PER_CYCLE": lambda v: _int(v, 1, 6),
    "WATCHLIST": lambda v: _watchlist(v),
    "WATCHLIST_REFRESH": lambda v: _choice(v.strip(), ("5", "10", "15", "30")),
    "WATCHLIST_PER_CYCLE": lambda v: _int(v, 1, 20),
    "SPORTS_ODDS": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "ODDS_MARKETS": lambda v: _markets(v),
    "ODDS_PER_CYCLE": lambda v: _int(v, 1, 10),
    "VIDEOS_MAX_AGE_DAYS": lambda v: _int(v, 1, 30),
    "VIDEOS_SKIP_SHORTS": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "FLIGHTS_RADIUS": lambda v: _choice(v.strip(), tuple(str(r) for r in RADIUS_CHOICES)),
    "FLIGHTS_PER_CYCLE": lambda v: _int(v, 1, 5),
    "FLIGHTS_OVERHEAD": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "FLIGHTS_TRACK": lambda v: _tracked(v),
    "FLIGHTS_STAR": lambda v: _tracked(v),
    "TV_MODE": lambda v: _choice(v.strip().lower(), ("cycle", "single")),
    "TV_PAGES": lambda v: _tv_pages(v),
    "TV_SECONDS": lambda v: _int(v, 5, 120),
    "TV_FLIGHT_POPUP": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "TV_POWER": lambda v: _choice(v.strip().lower(), ("on", "off")),
    "TV_OFF_HOURS": lambda v: _dim(v),
    "TV_ARCADE_STYLE": lambda v: _choice(v.strip().lower(), ("led", "pixels")),
    "TV_MAP_RADIUS": lambda v: _choice(v.strip(), tuple(str(r) for r in MAP_RADII)),
    "TV_MAP_STYLE": lambda v: _choice(v.strip().lower(), ("dark", "light")),
    "TV_MAP_PAN": lambda v: _map_pan(v),
    "TV_MAP_HOME": lambda v: _map_home(v),
}

MAX_FAILS = 5
LOCKOUT_SECONDS = 300
# wrong PINs from all devices together; stops guessing from many addresses at once
GLOBAL_MAX_FAILS = 20          # within GLOBAL_WINDOW...
GLOBAL_WINDOW = 3600
GLOBAL_LOCKOUT = 3600          # ...locks every new sign-in for an hour (signed-in phones keep working)

# Sent with every page. Inline script/style are how the pages are built; everything
# else is limited to this Pi, coin logos (https images) and the TV's web font.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
       "img-src 'self' data: blob: https:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP,
                    "Cross-Origin-Opener-Policy": "same-origin"}


def host_name(host_header):
    """'ticker.local:8080' -> 'ticker.local'; '[fe80::1]:8080' -> 'fe80::1'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else ""
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


LAN_SUFFIXES = (".local", ".lan", ".home", ".localdomain", ".home.arpa", ".internal", ".localnet")


def host_allowed(name, extra=()):
    """Requests must name this Pi: its own name, name.local, localhost, an IP address, or a
    name in WEB_ALLOWED_HOSTS. Blocks DNS rebinding (a web page that points its own
    domain at the Pi to reach this page through a visitor's browser)."""
    if not name:
        return True  # no Host header: not a browser
    try:
        ipaddress.ip_address(name.split("%")[0])
        return True
    except ValueError:
        pass
    me = os.uname().nodename.lower()
    name = name.rstrip(".")
    # this Pi's name under the home-network endings routers hand out; none of them can be
    # registered on the public internet, so an outside website can't use them
    return name in {"localhost", me, *extra} or any(name == me + sfx for sfx in LAN_SUFFIXES)


# --- validation --------------------------------------------------------------
# Every value from the phone goes through one of these before it touches settings.env.
# Each returns the exact string to store, or raises ValueError with a short message
# that the page shows to the user. Nothing is written unless every field passes.
COIN_RE = re.compile(r"[a-z0-9.\-]{1,20}(:[a-z0-9][a-z0-9_.\-]{0,99})?")
SYMBOL_RE = re.compile(r"[a-z0-9.\-]{1,20}")
LABELS = {"SYMBOLS": "Coins", "LAYOUT": "Layout", "TRANSITION": "Transition", "BRIGHTNESS": "Brightness",
          "SLEEP": "Time per coin", "DIM_HOURS": "Dim hours", "DIM_BRIGHTNESS": "Night brightness",
          "CURRENCY": "Currency", "REFRESH_RATE": "Refresh rate", "FEATURED": "Featured coins",
          "SCREENS": "Screens", "WEATHER_LAT": "Latitude", "WEATHER_LON": "Longitude",
          "WEATHER_PLACE": "Place name", "WEATHER_EXTRA": "More weather cities", "TEMP_UNIT": "Temperature unit", "TIMEZONE": "Time zone",
          "INDICES_SOURCE": "Indices source", "INDICES_VIEW": "Index change view", "INDICES_STYLE": "Index layout", "FOCUS": "Focus", "PORTFOLIO": "Portfolio", "PORTFOLIO_PRIVATE": "Private mode",
          "PORTFOLIO_PCT": "Portfolio %", "PORTFOLIO_HOLDINGS": "Holdings", "LIST_VIEW": "List view",
          "LIST_PAGE_SECONDS": "Seconds per page", "NEWS_FEEDS": "Crypto news feeds", "NEWS_GENERAL_FEEDS": "General news feeds",
          "NEWS_CRYPTO": "Crypto news", "NEWS_GENERAL": "General news",
          "NEWS_POLITICS": "Politics news", "NEWS_POLITICS_FEEDS": "Politics news feeds",
          "NEWS_PER_CYCLE": "Headlines per cycle", "NEWS_SPEED": "Scroll speed",
          "VIDEOS_CHANNELS": "YouTube channels", "VIDEOS_PER_CYCLE": "Videos per cycle",
          "ARCADE_PER_CYCLE": "Arcade scenes per cycle",
          "WATCHLIST": "Watchlist", "WATCHLIST_REFRESH": "Watchlist refresh",
          "WATCHLIST_PER_CYCLE": "Watchlist symbols per cycle",
          "SPORTS_ODDS": "Betting lines", "ODDS_MARKETS": "Prediction markets",
          "ODDS_PER_CYCLE": "Markets per cycle",
          "VIDEOS_MAX_AGE_DAYS": "Videos from the last", "VIDEOS_SKIP_SHORTS": "Skip Shorts",
          "FLIGHTS_RADIUS": "Flight radius", "FLIGHTS_PER_CYCLE": "Planes per cycle",
          "FLIGHTS_OVERHEAD": "Planes overhead", "FLIGHTS_TRACK": "Flights to track", "FLIGHTS_STAR": "Highlighted flights",
          "TV_MODE": "TV display mode", "TV_PAGES": "TV pages", "TV_SECONDS": "Seconds per TV page",
          "TV_FLIGHT_POPUP": "Flight pop-up", "TV_POWER": "TV dashboard on", "TV_OFF_HOURS": "TV off hours", "TV_ARCADE_STYLE": "Arcade look",
          "TV_MAP_RADIUS": "Flight map zoom", "TV_MAP_HOME": "Flight map home", "TV_MAP_STYLE": "Flight map look", "TV_MAP_PAN": "Flight map position"}


def _int(v, lo, hi):
    v = str(v).strip()
    if not re.fullmatch(r"-?\d{1,6}", v):
        raise ValueError("must be a whole number")
    n = int(v)
    if not lo <= n <= hi:
        raise ValueError(f"must be {lo}-{hi}")
    return str(n)


def _map_home(v):
    """'lat,lon' of the map's home; empty = use the weather location."""
    if not str(v).strip():
        return ""
    home = parse_home(v)
    if not home:
        raise ValueError("map home should be latitude, longitude (e.g. 26.30123, -98.16012)")
    return "%.5f,%.5f" % home


def _map_pan(v):
    """'east,north' in miles, each within the map's reach."""
    parts = str(v).split(",")
    try:
        e, n = (float(x) for x in parts)
    except ValueError:
        raise ValueError("map position should be two numbers: miles east, miles north")
    if not (abs(e) <= 100 and abs(n) <= 100):
        raise ValueError("the map can move at most 100 miles from home")
    return "%g,%g" % (round(e, 1), round(n, 1))


def _choice(v, options):
    if v not in options:
        raise ValueError(f"must be one of {', '.join(options)}")
    return v


def _dim(v):
    if v in ("", None):
        return ""
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", v.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 23:
        raise ValueError("use start-end hours, e.g. 22-7")
    if int(m[1]) == int(m[2]):
        raise ValueError("start and end hours must differ")
    return f"{int(m[1])}-{int(m[2])}"


def _float(v, lo, hi):
    v = str(v).strip()
    if not re.fullmatch(r"-?\d{1,3}(\.\d{1,10})?", v):
        raise ValueError("must be a number")
    n = float(v)
    if not lo <= n <= hi:
        raise ValueError(f"must be {lo} to {hi}")
    return f"{n:.4f}"


def _text(v, maxlen):
    v = re.sub(r"\s", " ", str(v))
    v = re.sub(r"[^\w ,.'()-]", "", v, flags=re.UNICODE)
    return re.sub(r"\s+", " ", v).strip()[:maxlen]


def _weather_extra(v):
    """Extra weather cities: 'Place|lat|lon;...' (up to 4), place names cleaned like
    WEATHER_PLACE. An empty value removes them all."""
    out = []
    for part in str(v).split(";"):
        if not part.strip():
            continue
        bits = part.split("|")
        if len(bits) != 3:
            raise ValueError("expected place|lat|lon")
        place = _text(bits[0], 60)
        if not place:
            raise ValueError("a city needs a name")
        out.append(f"{place}|{_float(bits[1], -90, 90)}|{_float(bits[2], -180, 180)}")
    if len(out) > 4:
        raise ValueError("4 extra cities max")
    return ";".join(out)


def _holdings(v):
    from portfolio import format_holdings, parse_holdings
    return format_holdings(parse_holdings(v, strict=True))


def _tz(v):
    v = (v or "").strip()
    if not v:
        return ""
    if len(v) > 64 or not re.fullmatch(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*", v):
        raise ValueError("unknown time zone")
    from zoneinfo import ZoneInfo
    try:
        ZoneInfo(v)
    except Exception:  # ZoneInfoNotFoundError is a KeyError, not a ValueError
        raise ValueError(f"unknown time zone {v!r}") from None
    return v


SCREENS = ("clock", "weather", "feargreed", "indices", "metals", "watchlist", "news", "videos", "sports", "odds",
           "flights", "arcade", "coins")


def _screens(v):
    allowed = SCREENS
    names = []
    for x in (n.strip().lower() for n in v.split(",")):
        if not x:
            continue
        if x not in allowed:
            raise ValueError(f"unknown screen: {x[:20]}")
        if x not in names:
            names.append(x)
    if "coins" in names:  # crypto prices always come last in the cycle
        names = [n for n in names if n != "coins"] + ["coins"]
    if not names:  # something has to be on; with everything off, show the coins
        names = ["coins"]
    return ",".join(names)


def _featured(v):
    syms = []
    for e in (x.strip().lower() for x in v.split(",")):
        if not e:
            continue
        if not SYMBOL_RE.fullmatch(e):
            raise ValueError(f"bad featured coin: {e[:20]}")
        if e not in syms:
            syms.append(e)
    if len(syms) > 30:
        raise ValueError("30 coins max")
    return ",".join(syms)


def _symbols(v):
    entries = []
    for e in (x.strip().lower() for x in v.split(",")):
        if not e:
            continue
        if not COIN_RE.fullmatch(e):
            raise ValueError(f"bad coin entry: {e[:40]}")
        if e not in entries:
            entries.append(e)
    if not entries:
        raise ValueError("add at least one coin")
    if len(entries) > 30:
        raise ValueError("30 coins max")
    return ",".join(entries)


def _feeds(v, allow_empty=False):
    """Feed URLs, one per line (or comma separated) -> comma-separated list."""
    urls = []
    for u in re.split(r"[\s,]+", str(v).strip()):
        if not u:
            continue
        if len(u) > 300 or not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[^\s,<>\"']*)?", u):
            raise ValueError(f"not a feed URL: {u[:60]}")
        if u not in urls:
            urls.append(u)
    if not urls and not allow_empty:
        raise ValueError("add at least one feed URL")
    if len(urls) > 8:
        raise ValueError("8 feeds max")
    return ",".join(urls)


def _favorites(v):
    """ESPN team favorites "id:ABBR,id:ABBR" (ids are numbers)."""
    out = []
    for part in (p.strip() for p in str(v).split(",")):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,10}):([A-Za-z0-9&.'-]{1,6})", part)
        if not m:
            raise ValueError(f"bad team: {part[:20]}")
        item = f"{m[1]}:{m[2].upper()}"
        if item not in out:
            out.append(item)
    if len(out) > 20:
        raise ValueError("20 favorites max")
    return ",".join(out)


def _channels(v):
    """YouTube channel links / @handles / ids, one per line -> canonical, comma separated.
    Empty is allowed (no channels yet)."""
    from videos import parse_entries
    return ",".join(parse_entries(v))


def _watchlist(v):
    """Yahoo symbols, one per line or comma separated, each optionally SYMBOL:LABEL.
    Empty is allowed (nothing on the watchlist yet)."""
    from watchlist import format_entries, parse_entries
    return format_entries(parse_entries(v))


def _tv_pages(v):
    """'crypto,chart' -> the same, every name checked (all off is saved as 'none')."""
    from tv import TV_PAGES
    names = [p.strip().lower() for p in str(v).split(",") if p.strip()]
    if names == ["none"]:
        names = []
    bad = [p for p in names if p not in TV_PAGES]
    if bad or len(set(names)) != len(names):
        raise ValueError("unknown or repeated TV page")
    return ",".join(names) or "none"  # "none", not empty: empty means "the default pages"


def _tracked(v):
    """Flight numbers, one per line or comma separated -> 'AA1234,UAL512'."""
    from flights import parse_tracked
    return ",".join(parse_tracked(v))


def _markets(v):
    """Polymarket / Kalshi links, one per line -> canonical entries, comma separated."""
    from markets import parse_entries
    return ",".join(parse_entries(v))


def _default_feeds():
    from news import DEFAULT_FEEDS
    return DEFAULT_FEEDS


def _default_general_feeds():
    from news import DEFAULT_GENERAL_FEEDS
    return DEFAULT_GENERAL_FEEDS


def _default_politics_feeds():
    from news import DEFAULT_POLITICS_FEEDS
    return DEFAULT_POLITICS_FEEDS


def _sports_keys():
    from sports import LEAGUES, TOP_CHOICES
    keys = {}
    for lg in LEAGUES:
        k = lg.key.upper()
        keys[f"SPORTS_{k}"] = lambda v: _choice(v.strip().lower(), ("on", "off"))
        choices = tuple(str(n) for n in TOP_CHOICES[lg.rankings])
        keys[f"SPORTS_{k}_TOP"] = lambda v, c=choices: _choice(str(v).strip(), c)
        keys[f"SPORTS_{k}_FAVORITES"] = lambda v: _favorites(v)
        LABELS[f"SPORTS_{k}"] = lg.name
        LABELS[f"SPORTS_{k}_TOP"] = f"{lg.name} top teams"
        LABELS[f"SPORTS_{k}_FAVORITES"] = f"{lg.name} favorites"
    return keys


EDITABLE.update(_sports_keys())


def _refresh(v):
    v = str(v).strip().lower()
    if v in ("auto", "0", ""):
        return "auto"
    return _int(v, 60, 3600)


def _coins_meta(items):
    """Names/icons of coins picked in search (display only). Bad entries are dropped."""
    if not isinstance(items, list):
        raise ValueError("bad coin details")
    out = []
    for c in items[:50]:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str):
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.\-]{0,99}", c["id"]):
            continue
        thumb = c.get("thumb") or c.get("image") or ""
        if not (isinstance(thumb, str) and thumb.startswith("https://") and len(thumb) < 500):
            thumb = ""
        out.append({"id": c["id"], "name": _text(c.get("name") or "", 60),
                    "symbol": _text(c.get("symbol") or "", 20), "thumb": thumb})
    return out


# --- settings.env read/write ---------------------------------------------------
def read_settings(path):
    out = {}
    if os.path.exists(path):
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_settings(path, updates):
    """Update KEY=value lines in place (keeping comments); append new keys."""
    for key, value in updates.items():  # last line of defence against injecting lines
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or re.search(r"[\r\n\x00]", str(value)):
            raise ValueError(f"refusing to write {key!r}")
    lines = []
    if os.path.exists(path):
        with open(path) as fh:
            lines = fh.read().splitlines()
    done = set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in updates:
            lines[i] = f"{key}={updates[key]}"
            done.add(key)
    for key, value in updates.items():
        if key not in done:
            lines.append(f"{key}={value}")
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    if os.path.exists(path):  # keep the owner so you can still edit it by hand
        st = os.stat(path)
        os.chmod(tmp, st.st_mode & 0o777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except (PermissionError, AttributeError):
            pass
    os.replace(tmp, path)


# --- app state ---------------------------------------------------------------
class WebApp:
    def __init__(self, env_path, ticker=None, search=None, updater=None):
        self.env_path = env_path
        self.ticker = ticker
        self.updater = updater
        self.search_fn = search  # callable(query) -> list of coins
        self.fails = {}  # ip -> (count, locked_until)
        self.recent_fails = []  # times of wrong PINs from any device (GLOBAL_WINDOW)
        self.global_until = 0.0
        os.makedirs(CACHE, exist_ok=True)
        secret_path = os.path.join(CACHE, "web_secret")
        if not os.path.exists(secret_path):
            with open(secret_path, "w") as fh:
                fh.write(secrets.token_hex(32))
            os.chmod(secret_path, 0o600)
        with open(secret_path) as fh:
            self.secret = fh.read().strip().encode()

    # auth: the cookie is an HMAC of the PIN, so changing WEB_PIN logs everyone out
    def pin(self):
        return read_settings(self.env_path).get("WEB_PIN", "")

    def allowed_hosts(self):
        raw = read_settings(self.env_path).get("WEB_ALLOWED_HOSTS", "")
        return {h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip()}

    def token(self):
        return hmac.new(self.secret, self.pin().encode(), hashlib.sha256).hexdigest()

    def authed(self, cookie_header):
        if not self.pin():
            return True
        c = SimpleCookie(cookie_header or "")
        return "tk" in c and hmac.compare_digest(c["tk"].value, self.token())

    def login(self, ip, pin):
        now = time.time()
        if now < self.global_until:
            return False, f"Too many wrong PINs. Sign-in is paused for {int(self.global_until - now) // 60 + 1} min."
        count, until = self.fails.get(ip, (0, 0))
        if now < until:
            return False, f"Too many tries. Wait {int(until - now)}s."
        if not isinstance(pin, (str, int)) or len(str(pin)) > 64:
            pin = ""
        expected = self.pin()
        if expected and hmac.compare_digest(str(pin).encode(), expected.encode()):
            self.fails.pop(ip, None)
            return True, ""
        if expected:  # no PIN set: nothing to guess
            self.recent_fails = [t for t in self.recent_fails if now - t < GLOBAL_WINDOW] + [now]
            if len(self.recent_fails) >= GLOBAL_MAX_FAILS:
                self.global_until, self.recent_fails = now + GLOBAL_LOCKOUT, []
                log.warning("settings page: %d wrong PINs within an hour; sign-in paused for an hour",
                            GLOBAL_MAX_FAILS)
        if len(self.fails) > 1000:  # forget old entries so this can't grow without end
            self.fails = {k: v for k, v in self.fails.items() if v[1] > now}
        count += 1
        until = now + LOCKOUT_SECONDS if count >= MAX_FAILS else 0
        self.fails[ip] = (0 if until else count, until)
        return False, "Wrong PIN." if not until else f"Locked for {LOCKOUT_SECONDS // 60} min."

    # coin names/icons for the list
    def _meta(self):
        try:
            with open(COIN_META) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def remember_coins(self, coins):
        meta = self._meta()
        if len(meta) > 500:  # keep the file small
            meta = {}
        for c in coins:
            if c.get("id"):
                meta[c["id"]] = {"name": c.get("name"), "symbol": c.get("symbol"),
                                 "image": c.get("thumb") or c.get("image")}
        with open(COIN_META, "w") as fh:
            json.dump(meta, fh)

    def settings(self):
        s = read_settings(self.env_path)

        def clean(key, default):
            """The stored value if it passes the same check as a save, else the default,
            so one bad hand edit in settings.env can't make every later save fail."""
            raw = s.get(key, "")
            if raw == "":
                return default
            try:
                return EDITABLE[key](raw)
            except ValueError:
                log.warning("settings.env has an invalid %s=%r; the page shows %r", key, raw, default)
                return default

        meta = self._meta()
        live = {a["symbol"].lower(): a for a in (self.ticker.assets if self.ticker else [])}
        coins = []
        for entry in (s.get("SYMBOLS") or "btc,eth").split(","):
            entry = entry.strip().lower()
            if not COIN_RE.fullmatch(entry):
                continue
            sym, _, cid = entry.partition(":")
            a = live.get(sym, {})
            m = meta.get(cid or a.get("id", ""), {})
            custom = os.path.exists(os.path.join(ICON_DIR, f"{sym}.png"))
            coins.append({"entry": entry, "symbol": sym.upper(),
                          "name": m.get("name") or a.get("name") or "",
                          "image": (f"/icons/{sym}.png?v={int(os.path.getmtime(os.path.join(ICON_DIR, sym + '.png')))}"
                                    if custom else m.get("image") or a.get("image") or ""),
                          "custom_icon": custom,
                          "price": a.get("price")})
        return {
            "coins": coins,
            "layout": clean("LAYOUT", "classic"),
            "transition": clean("TRANSITION", "scroll"),
            "brightness": int(clean("BRIGHTNESS", "70")),
            "sleep": int(clean("SLEEP", "5")),
            "dim_hours": clean("DIM_HOURS", ""),
            "dim_brightness": int(clean("DIM_BRIGHTNESS", "15")),
            "currency": clean("CURRENCY", "usd"),
            "refresh_rate": clean("REFRESH_RATE", "auto"),
            "usage": (self.ticker.usage.summary(self.ticker.interval()) if self.ticker else None),
            "pin_set": bool(s.get("WEB_PIN")),
            "featured": [x for x in clean("FEATURED", "").split(",") if x],
            "portfolio": clean("PORTFOLIO", "off"),
            "portfolio_private": clean("PORTFOLIO_PRIVATE", "on"),
            "portfolio_pct": clean("PORTFOLIO_PCT", "24h"),
            # parsed quietly: a bad hand edit must not put holdings in a log line
            "portfolio_holdings": {k: [q, c] for k, (q, c) in __import__("portfolio").parse_holdings(
                s.get("PORTFOLIO_HOLDINGS", "")).items()},
            "screens": clean("SCREENS", "clock,feargreed,indices,coins").split(","),
            "screen_names": list(SCREENS),
            "indices_source": clean("INDICES_SOURCE", "coingecko"),
            "indices_view": clean("INDICES_VIEW", "percent"),
            "indices_style": clean("INDICES_STYLE", "charts"),
            "weather_place": clean("WEATHER_PLACE", "") or ("Edinburg, Texas, US" if not s.get("WEATHER_LAT") else ""),
            "weather_extra": [p for p in clean("WEATHER_EXTRA", "").split(";") if p],
            "weather_lat": clean("WEATHER_LAT", "26.3017"),
            "weather_lon": clean("WEATHER_LON", "-98.1633"),
            "temp_unit": clean("TEMP_UNIT", "F"),
            "timezone": clean("TIMEZONE", ""),
            "focus": clean("FOCUS", "off"),
            "list_view": clean("LIST_VIEW", "off"),
            "list_page_seconds": int(clean("LIST_PAGE_SECONDS", "6")),
            "news_feeds": clean("NEWS_FEEDS", ",".join(_default_feeds())).split(","),
            "news_per_cycle": int(clean("NEWS_PER_CYCLE", "3")),
            "news_crypto": clean("NEWS_CRYPTO", "on"),
            "news_general": clean("NEWS_GENERAL", "off"),
            "news_general_feeds": [u for u in clean("NEWS_GENERAL_FEEDS",
                                                    ",".join(_default_general_feeds())).split(",") if u],
            "news_politics": clean("NEWS_POLITICS", "off"),
            "news_politics_feeds": [u for u in clean("NEWS_POLITICS_FEEDS",
                                                     ",".join(_default_politics_feeds())).split(",") if u],
            "news_speed": clean("NEWS_SPEED", "normal"),
            "videos_channels": [c for c in clean("VIDEOS_CHANNELS", "").split(",") if c],
            "videos_per_cycle": int(clean("VIDEOS_PER_CYCLE", "3")),
            "arcade_per_cycle": int(clean("ARCADE_PER_CYCLE", "1")),
            "watchlist": [e for e in clean("WATCHLIST", "").split(",") if e],
            "watchlist_refresh": int(clean("WATCHLIST_REFRESH", "10")),
            "watchlist_per_cycle": int(clean("WATCHLIST_PER_CYCLE", "5")),
            "watchlist_status": self._watchlist_status(clean),
            "watchlist_packs": self._watchlist_packs(),
            "sports_odds": clean("SPORTS_ODDS", "off"),
            "odds_markets": [e for e in clean("ODDS_MARKETS", "").split(",") if e],
            "odds_per_cycle": int(clean("ODDS_PER_CYCLE", "3")),
            "odds_status": self._odds_status(clean),
            "videos_max_age_days": int(clean("VIDEOS_MAX_AGE_DAYS", "3")),
            "videos_skip_shorts": clean("VIDEOS_SKIP_SHORTS", "on"),
            "videos_status": self._videos_status(clean),
            "flights_radius": int(clean("FLIGHTS_RADIUS", "10")),
            "flights_per_cycle": int(clean("FLIGHTS_PER_CYCLE", "3")),
            "flights_overhead": clean("FLIGHTS_OVERHEAD", "on"),
            "flights_track": [f for f in clean("FLIGHTS_TRACK", "").split(",") if f],
            "flights_star": [f for f in clean("FLIGHTS_STAR", "").split(",") if f],
            "flights_status": self._flights_status(),
            "device": "tv" if s.get("DEVICE", "").strip().lower() == "tv" else "led",
            "tv_mode": clean("TV_MODE", "cycle"),
            "tv_pages": self._tv_pages_setting(clean),
            "tv_seconds": int(clean("TV_SECONDS", "15")),
            "tv_flight_popup": clean("TV_FLIGHT_POPUP", "on"),
            "tv_power": clean("TV_POWER", "on"),
            "tv_off_hours": clean("TV_OFF_HOURS", ""),
            "tv_arcade_style": clean("TV_ARCADE_STYLE", "led"),
            "tv_map_radius": int(clean("TV_MAP_RADIUS", "20")),
            "tv_map_style": clean("TV_MAP_STYLE", "dark"),
            "tv_map_pan": list(parse_pan(s.get("TV_MAP_PAN", ""))),
            "tv_map_home": s.get("TV_MAP_HOME", "").strip(),
            "tv_map_radii": list(MAP_RADII),
            "tv_page_names": [[p, TV_PAGE_NAMES[p]] for p in TV_PAGES],
            "airlines": self._airlines(clean),
            "sports": self._sports(clean),
        }

    @staticmethod
    def _tv_pages_setting(clean):
        raw = clean("TV_PAGES", None)
        return parse_pages(raw) if raw is not None else list(DEFAULT_TV_PAGES)

    def tv_data(self):
        if not self.ticker or not hasattr(self.ticker, "weather"):
            raise ValueError("the ticker isn't running")
        from tv import payload
        return payload(self.ticker)

    def _flights_status(self):
        tracker = getattr(self.ticker, "tracker", None)
        return tracker.status_for() if tracker else {}

    def _airlines(self, clean):
        """Airlines with a picture on the panel: ones seen recently, ones you're tracking,
        and any with an uploaded logo. [{icao, iata, name, custom}] sorted by name."""
        from flights import FLIGHT_RE, IATA_ICAO
        seen = dict(COMMON_AIRLINES)  # ready for a picture before one ever flies by
        flights = getattr(self.ticker, "flights", None)
        if flights is not None:
            seen.update(flights.lookups.seen_airlines())
        for f in clean("FLIGHTS_TRACK", "").split(","):
            m = FLIGHT_RE.fullmatch(f) if f else None
            if m:
                pre = m[1]
                icao = pre if len(pre) == 3 and pre.isalpha() else IATA_ICAO.get(pre, "")
                if icao and icao not in seen:
                    seen[icao] = (pre if len(pre) == 2 else "", "")
        try:
            for name in os.listdir(AIRLINE_DIR):
                code = name[:-4].upper()
                if name.endswith(".png") and AIRLINE_RE.fullmatch(code) and code not in seen:
                    seen[code] = ("", "")
        except OSError:
            pass
        out = []
        for icao, (iata, name) in seen.items():
            if not iata:
                iata = next((k for k, v in IATA_ICAO.items() if v == icao), "")
            out.append({"icao": icao, "iata": iata, "name": name,
                        "custom": os.path.exists(os.path.join(AIRLINE_DIR, f"{icao}.png"))})
        return sorted(out, key=lambda a: (a["name"] or a["icao"]).lower())

    def save_airline_icon(self, code, data):
        """Your own logo for an airline: icons/airlines/<ICAO>.png (shown instead of the tile).
        Takes the 3-letter ICAO code (AAL) or a 2-character IATA code it knows (AA)."""
        from flights import IATA_ICAO
        code = (code or "").strip().upper()
        code = IATA_ICAO.get(code, code)
        if not AIRLINE_RE.fullmatch(code):
            raise ValueError("unknown airline code: use the 3-letter one (e.g. AMX)")
        img = self._read_picture(data)
        os.makedirs(AIRLINE_DIR, exist_ok=True)
        img.save(os.path.join(AIRLINE_DIR, f"{code}.png"))

    def reset_airline_icon(self, code):
        code = (code or "").upper()
        path = os.path.join(AIRLINE_DIR, f"{code}.png")
        if AIRLINE_RE.fullmatch(code) and os.path.exists(path):
            os.remove(path)

    def airline_badge_png(self, code, iata=""):
        """The airline's picture as the panel draws it, enlarged for the phone page."""
        from render import Renderer
        code = (code or "").upper()
        iata = (iata or "").upper()
        if not AIRLINE_RE.fullmatch(code) or (iata and not re.fullmatch(r"[A-Z0-9]{2}", iata)):
            raise ValueError("bad airline code")
        r = self.ticker.renderer if self.ticker else Renderer(64, 32)
        img = r.airline_badge(code, iata).resize((64, 64), Image.NEAREST)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def _videos_status(self, clean):
        """Per channel: {"ok": True, "name"} once fetched, {"ok": False, "error"} if it
        failed, None if not checked yet (the screen off, or the first fetch pending)."""
        entries = [c for c in clean("VIDEOS_CHANNELS", "").split(",") if c]
        videos = getattr(self.ticker, "videos", None)
        if videos is None:
            return {e: None for e in entries}
        return videos.status_for(entries)

    def _watchlist_status(self, clean):
        """Per symbol: {"ok": True, "name"} once fetched, {"ok": False, "error"} if it
        failed, None if not checked yet (the screen off, or the first fetch pending)."""
        from watchlist import entries_from_env
        entries = entries_from_env(clean("WATCHLIST", ""))
        wl = getattr(self.ticker, "watchlist", None)
        if wl is None:
            return {sym: None for sym, _ in entries}
        return wl.status_for(entries)

    def _odds_status(self, clean):
        entries = [e for e in clean("ODDS_MARKETS", "").split(",") if e]
        markets = getattr(self.ticker, "markets", None)
        if markets is None:
            return {e: None for e in entries}
        return markets.status_for(entries)

    @staticmethod
    def _watchlist_packs():
        from watchlist import PACKS
        return [{"name": name, "entries": entries.split(",")} for name, entries in PACKS]

    def _sports(self, clean):
        """One entry per league for the Sports cards (out-of-season ones flagged)."""
        from sports import LEAGUES, TOP_CHOICES, in_season, parse_favorites
        out = []
        for lg in LEAGUES:
            k = lg.key.upper()
            favs = parse_favorites(clean(f"SPORTS_{k}_FAVORITES", ""))
            out.append({"key": lg.key, "name": lg.name, "in_season": in_season(lg), "rankings": lg.rankings,
                        "on": clean(f"SPORTS_{k}", "on" if lg.default_on else "off") == "on",
                        "top": int(clean(f"SPORTS_{k}_TOP", str(lg.default_top))),
                        "top_choices": list(TOP_CHOICES[lg.rankings]),
                        "favorites": [{"id": i, "abbr": a} for i, a in favs]})
        return out

    def team_search(self, league, query):
        sports = getattr(self.ticker, "sports", None)
        if sports is None:
            from sports import Sports
            sports = self._sports_client = getattr(self, "_sports_client", None) or Sports({})
        return sports.search_teams(league, query)

    def status(self):
        """Status section: price freshness, uptime, Wi-Fi, last error, software version."""
        import sysinfo
        return {
            "now": time.time(),
            "ticker": self.ticker.status() if self.ticker else None,
            "system_uptime": sysinfo.system_uptime(),
            "wifi": sysinfo.wifi(),
            "temp": sysinfo.temperature(),
            "temp_peak": sysinfo.TEMPS.peak(),
            "throttled": sysinfo.throttled(),
            "update": self.updater.status() if self.updater else None,
        }

    def save_icon(self, symbol, data):
        """Store an uploaded picture as icons/<symbol>.png (it overrides the default)."""
        if not SYMBOL_RE.fullmatch(symbol):
            raise ValueError("bad coin")
        img = self._read_picture(data)
        os.makedirs(ICON_DIR, exist_ok=True)
        img.save(os.path.join(ICON_DIR, f"{symbol}.png"))
        if self.ticker:
            self.ticker.request_reload()

    @staticmethod
    def _read_picture(data):
        """Uploaded bytes -> an RGBA picture no bigger than 256 px, or ValueError."""
        if not data or len(data) > MAX_UPLOAD:
            raise ValueError("picture missing or too large")
        try:
            img = Image.open(io.BytesIO(data))
            if img.width * img.height > 40_000_000:  # ~40 MP; a Pi Zero has 512 MB of RAM
                raise ValueError("that picture is too big")
            img.load()
        except ValueError:
            raise
        except Exception:
            raise ValueError("that file isn't a picture I can read")
        img = img.convert("RGBA")
        img.thumbnail((256, 256))
        return img

    def reset_icon(self, symbol):
        path = os.path.join(ICON_DIR, f"{symbol}.png")
        if SYMBOL_RE.fullmatch(symbol) and os.path.exists(path):
            os.remove(path)
        if self.ticker:
            self.ticker.request_reload()

    def save(self, data):
        """Validate every field first; write settings.env only if all of them pass."""
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        updates = {}
        for key, check in EDITABLE.items():
            if key.lower() not in data:
                continue
            raw = data[key.lower()]
            if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
                raise ValueError(f"{LABELS[key]}: wrong type")
            if len(str(raw)) > 2000:
                raise ValueError(f"{LABELS[key]}: too long")
            try:
                updates[key] = check(str(raw))
            except ValueError as exc:
                raise ValueError(f"{LABELS[key]}: {exc}") from None
        if "featured" in data and "SYMBOLS" in updates:  # featured coins must be on the list
            listed = {e.partition(":")[0] for e in updates["SYMBOLS"].split(",")}
            updates["FEATURED"] = ",".join(f for f in updates.get("FEATURED", "").split(",") if f in listed)
        meta = _coins_meta(data["coins_meta"]) if "coins_meta" in data else []
        write_settings(self.env_path, updates)
        if meta:
            self.remember_coins(meta)
        if self.ticker:
            self.ticker.request_reload()
        return updates

    def icon_png(self):
        """Home-screen icon: the current ticker screen, LED-style."""
        t = self.ticker
        img = None
        if t and t.assets:
            img = t.renderer._chart_screen(t.assets[0])
        if img is None:
            from render import Renderer
            img = Renderer(64, 32).message("$")
        big = img.resize((img.width * 3, img.height * 3), Image.NEAREST)
        out = Image.new("RGB", (192, 192), (0, 0, 0))
        out.paste(big, (0, (192 - big.height) // 2))
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue()


# --- HTTP --------------------------------------------------------------------
def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "crypto-ticker"

        def log_message(self, fmt, *args):
            log.debug("%s " + fmt, self.client_address[0], *args)

        def _send(self, code, body, ctype="application/json", headers=None):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _length(self, limit):
            """Content-Length as an int, or raise ValueError/OverflowError."""
            raw = self.headers.get("Content-Length") or "0"
            if not raw.isdigit():
                raise ValueError("bad Content-Length")
            n = int(raw)
            if n > limit:
                raise OverflowError("request too large")
            return n

        def _body(self):
            n = self._length(65536)
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, UnicodeDecodeError):
                raise ValueError("request isn't valid JSON") from None
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            return data

        def _authed(self):
            return app.authed(self.headers.get("Cookie"))

        def _local(self):
            """A request from this Pi itself (the TV's kiosk browser)."""
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _host_ok(self):
            return host_allowed(host_name(self.headers.get("Host")), app.allowed_hosts())

        def _same_origin(self):
            """A change must come from this page itself, not another website the phone is
            showing (browsers always say where a POST comes from)."""
            origin = self.headers.get("Origin")
            if origin is None:
                return True  # not sent by a browser (curl, scripts on the Pi)
            o = urlparse(origin)
            return o.scheme in ("http", "https") and (o.netloc or "").lower() == (self.headers.get("Host") or "").lower()

        def do_GET(self):
            url = urlparse(self.path)
            if not self._host_ok():
                return self._send(421, {"error": "unknown host name; add it to WEB_ALLOWED_HOSTS"})
            if url.path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if url.path in ("/icon.png", "/apple-touch-icon.png"):
                return self._send(200, app.icon_png(), "image/png")
            m = re.fullmatch(r"/icons/([a-z0-9.\-]+)\.png", url.path)
            if m and os.path.exists(os.path.join(ICON_DIR, m[1] + ".png")):
                with open(os.path.join(ICON_DIR, m[1] + ".png"), "rb") as fh:
                    return self._send(200, fh.read(), "image/png")
            m = re.fullmatch(r"/icons/airlines/([A-Z]{3})\.png", url.path)
            if m and os.path.exists(os.path.join(AIRLINE_DIR, m[1] + ".png")):
                with open(os.path.join(AIRLINE_DIR, m[1] + ".png"), "rb") as fh:
                    return self._send(200, fh.read(), "image/png")
            if url.path == "/api/state":
                return self._send(200, {"authed": self._authed(), "pin_set": bool(app.pin())})
            m = re.fullmatch(r"/api/tv/arcade(?:/(\d{1,2})\.png)?", url.path)
            if m and (self._local() or self._authed()):
                from tv import arcade_list, arcade_sheet
                if m[1] is None:
                    return self._send(200, {"scenes": arcade_list()})
                try:
                    return self._send(200, arcade_sheet(int(m[1])), "image/png")
                except IndexError:
                    return self._send(404, {"error": "no such scene"})
            if url.path in ("/tv", "/api/tv"):
                # The TV's own browser (on this Pi) needs no PIN; anyone else signs in first.
                if not (self._local() or self._authed()):
                    if url.path == "/tv":
                        return self._send(302, b"", headers={"Location": "/"})
                    return self._send(401, {"error": "login required"})
                if url.path == "/tv":
                    return self._send(200, tv_page(), "text/html; charset=utf-8")
                try:
                    return self._send(200, app.tv_data())
                except ValueError as exc:
                    return self._send(503, {"error": str(exc)})
            if not self._authed():
                return self._send(401, {"error": "login required"})
            if url.path == "/api/settings":
                return self._send(200, app.settings())
            if url.path == "/api/status":
                return self._send(200, app.status())
            if url.path == "/api/airline-badge":
                q = parse_qs(url.query)
                try:
                    png = app.airline_badge_png(q.get("code", [""])[0], q.get("iata", [""])[0])
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, png, "image/png")
            if url.path == "/api/geocode":
                q = parse_qs(url.query).get("q", [""])[0].strip()[:120]
                if len(q) < 3:
                    return self._send(200, {"places": []})
                try:
                    from feeds import geocode, geocode_address
                    if parse_qs(url.query).get("kind", [""])[0] == "address":
                        return self._send(200, {"places": geocode_address(q)})
                    return self._send(200, {"places": geocode(q)})
                except Exception as exc:
                    log.warning("geocode failed: %s", exc)
                    return self._send(502, {"error": "Location lookup failed. Check the Pi's internet."})
            if url.path == "/api/teams":
                qs = parse_qs(url.query)
                league = qs.get("league", [""])[0][:10]
                q = qs.get("q", [""])[0].strip()[:40]
                try:
                    return self._send(200, {"teams": app.team_search(league, q)})
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                except Exception as exc:
                    log.warning("team search failed: %s", exc)
                    return self._send(502, {"error": "Team search failed. Check the Pi's internet."})
            if url.path == "/api/search":
                q = parse_qs(url.query).get("q", [""])[0].strip()[:64]
                if len(q) < 2:
                    return self._send(200, {"coins": []})
                try:
                    return self._send(200, {"coins": app.search_fn(q) if app.search_fn else []})
                except Exception as exc:  # network trouble shouldn't kill the server
                    log.warning("search failed: %s", exc)
                    return self._send(502, {"error": "Search failed. Check the Pi's internet."})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            if not self._host_ok():
                return self._send(421, {"error": "unknown host name; add it to WEB_ALLOWED_HOSTS"})
            if not self._same_origin():
                return self._send(403, {"error": "request from another website refused"})
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if url.path in ("/api/login", "/api/settings", "/api/update", "/api/rollback", "/api/power") and ctype != "application/json":
                return self._send(415, {"error": "send JSON"})
            try:
                body = self._body() if url.path in ("/api/login", "/api/settings", "/api/update", "/api/rollback", "/api/power") else None
            except OverflowError as exc:
                return self._send(413, {"error": str(exc)})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            if url.path == "/api/login":
                ok, msg = app.login(self.client_address[0], body.get("pin", ""))
                if not ok:
                    return self._send(403, {"error": msg})
                cookie = f"tk={app.token()}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"
                return self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
            if not self._authed():
                return self._send(401, {"error": "login required"})
            if url.path in ("/api/icon", "/api/icon/reset"):
                sym = parse_qs(url.query).get("sym", [""])[0].lower()
                try:
                    if url.path == "/api/icon":
                        try:
                            n = self._length(MAX_UPLOAD)
                        except OverflowError:
                            return self._send(413, {"error": "picture too large"})
                        app.save_icon(sym, self.rfile.read(n))
                    else:
                        app.reset_icon(sym)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, {"ok": True})
            if url.path in ("/api/airline-icon", "/api/airline-icon/reset"):
                code = parse_qs(url.query).get("code", [""])[0]
                try:
                    if url.path == "/api/airline-icon":
                        try:
                            n = self._length(MAX_UPLOAD)
                        except OverflowError:
                            return self._send(413, {"error": "picture too large"})
                        app.save_airline_icon(code, self.rfile.read(n))
                    else:
                        app.reset_airline_icon(code)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, {"ok": True})
            if url.path in ("/api/update", "/api/rollback"):
                if not app.updater:
                    return self._send(404, {"error": "updates aren't available here"})
                from updater import UpdateError
                try:
                    if url.path == "/api/update":
                        app.updater.start_update()
                    else:
                        app.updater.start_rollback()
                except UpdateError as exc:
                    return self._send(409, {"error": str(exc)})
                return self._send(202, {"ok": True})
            if url.path == "/api/power":
                action = (body or {}).get("action") if isinstance(body, dict) else None
                if action not in ("shutdown", "restart"):
                    return self._send(400, {"error": "action must be shutdown or restart"})
                ok, msg = power(action)
                return self._send(202 if ok else 503, {"ok": ok} if ok else {"error": msg})
            if url.path == "/api/settings":
                try:
                    saved = app.save(body)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, {"ok": True, "saved": saved})
            self._send(404, {"error": "not found"})

    return Handler


POWER_HELP = ("This Pi isn't allowed to shut itself down yet. Over SSH run once: "
              "cd ~/crypto-ticker && ./install.sh --power")


def power(action, run=subprocess.run):
    """Shut the Pi down or restart it, the clean way (the SD card is safe to unplug once the
    green light stops). Only when running as the service; a non-root service (the TV) needs
    the permission install.sh --tv / --power gives it. Returns (ok, error message)."""
    if not os.environ.get("INVOCATION_ID"):
        return False, "Shut down and restart only work when the ticker runs as its service."
    cmd = ["systemctl", "poweroff" if action == "shutdown" else "reboot", "--no-ask-password"]
    try:
        r = run(cmd, capture_output=True, text=True, timeout=15)
    except Exception as exc:
        log.warning("power %s failed: %s", action, exc)
        return False, f"Couldn't {action}: {exc}"
    if r.returncode != 0:
        log.warning("power %s refused: %s", action, (r.stderr or "").strip()[:200])
        return False, POWER_HELP if os.geteuid() != 0 else f"Couldn't {action}: {(r.stderr or '').strip()[:120]}"
    log.info("power: %s requested from the phone page", action)
    return True, ""


def start(app, port=8080):
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(app))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="webui").start()
    try:
        import sysinfo
        sysinfo.TEMPS.start()  # the day's peak temperature for the Status section
    except Exception as exc:
        log.warning("temperature log: %s", exc)
    log.info("settings page on http://%s.local:%d", os.uname().nodename, port)
    return server


PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Ticker">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<title>Ticker</title>
<style>
:root{--bg:#0b0d10;--card:#16191e;--line:#262a31;--text:#eef1f5;--muted:#8a93a0;--accent:#f5b400;--up:#1fd07a;--down:#ff4d3d}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.4 -apple-system,system-ui,sans-serif;
 padding:env(safe-area-inset-top) 16px calc(env(safe-area-inset-bottom) + 24px)}
h1{font-size:28px;margin:18px 0 4px}h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:26px 4px 8px}
.card{background:var(--card);border-radius:14px;overflow:hidden}
.row{display:flex;align-items:center;gap:12px;padding:12px 14px;border-top:1px solid var(--line);min-height:56px}
.row:first-child{border-top:0}
.row img,.ph{width:30px;height:30px;border-radius:50%;background:#222;flex:none}
.grow{flex:1;min-width:0}.sym{font-weight:700}.name{color:var(--muted);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.btn{border:0;background:#232830;color:var(--text);width:38px;height:38px;border-radius:10px;font-size:17px}
.btn:disabled{opacity:.25}.del{color:var(--down)}.star{color:#5a616b;font-size:20px}.star.on{color:var(--accent)}
.pic{position:relative;flex:none;border:0;background:none;padding:0}.pic:after{content:"✎";position:absolute;right:-4px;bottom:-4px;font-size:11px;
 background:#2b313a;color:var(--text);border-radius:50%;width:16px;height:16px;line-height:16px;text-align:center}
.link{color:var(--accent);text-decoration:none}
input[type=search],input[type=password]{width:100%;padding:13px 14px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--text);font-size:17px}
.hold{padding:9px 10px;border-radius:10px;border:1px solid var(--line);background:#0f1216;color:var(--text);font-size:16px}
.seg{display:flex;width:100%;background:#0f1216;border-radius:10px;padding:3px;gap:3px}
.seg button{flex:1;border:0;background:none;color:var(--muted);padding:9px 0;border-radius:8px;font-size:15px}
.seg button.on{background:#2b313a;color:var(--text);font-weight:600}
input[type=range]{width:100%;accent-color:var(--accent)}
select{background:#232830;color:var(--text);border:0;border-radius:8px;padding:8px;font-size:16px}
.val{color:var(--muted);font-variant-numeric:tabular-nums;min-width:48px;text-align:right}
.rank{color:var(--muted);font-size:13px}.add{color:var(--accent);font-size:26px;font-weight:300}
#toast{position:fixed;left:50%;bottom:calc(env(safe-area-inset-bottom) + 20px);transform:translateX(-50%);background:#2b313a;
 padding:10px 18px;border-radius:20px;font-size:15px;opacity:0;transition:opacity .25s;pointer-events:none}
#toast.show{opacity:1}.err{color:var(--down)}
.hint{color:var(--muted);font-size:13px;margin:8px 4px}
.chip{display:inline-flex;align-items:center;gap:6px;background:#232830;border-radius:16px;padding:5px 6px 5px 11px;font-weight:600;font-size:14px}
.chip button{border:0;background:#39404a;color:var(--down);border-radius:50%;width:22px;height:22px;font-size:12px;line-height:22px;padding:0}
.chip:first-letter{color:var(--accent)}
.login{max-width:320px;margin:22vh auto 0;text-align:center}
.login button{margin-top:12px;width:100%;padding:13px;border:0;border-radius:12px;background:var(--accent);color:#000;font-size:17px;font-weight:600}
.switch{position:relative;width:51px;height:31px;flex:none}.switch input{display:none}
.switch span{position:absolute;inset:0;background:#39404a;border-radius:31px;transition:.2s}
.switch span:before{content:"";position:absolute;width:27px;height:27px;left:2px;top:2px;background:#fff;border-radius:50%;transition:.2s}
.switch input:checked+span{background:var(--up)}.switch input:checked+span:before{transform:translateX(20px)}
</style></head><body>
<div id="app"></div><div id="toast"></div>
<script>
const $=s=>document.querySelector(s), app=$('#app');
let S=null, saveTimer=null, searchTimer=null, pendingMeta=[];
const esc=t=>String(t??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(msg,bad){const t=$('#toast');t.textContent=msg;t.className='show'+(bad?' err':'');clearTimeout(t._h);t._h=setTimeout(()=>t.className='',1600)}
async function api(path,body){
  const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const j=await r.json().catch(()=>({}));
  if(r.status==401){showLogin();throw new Error('login')}
  if(!r.ok)throw new Error(j.error||('HTTP '+r.status));
  return j;
}
function showLogin(msg){
  app.innerHTML=`<div class="login"><h1>Ticker</h1><p class="hint">Enter PIN</p>
  <input id="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus>
  <button id="go">Unlock</button><p class="err" id="lerr">${esc(msg||'')}</p></div>`;
  const go=async()=>{try{await api('/api/login',{pin:$('#pin').value});load()}catch(e){if(e.message!='login')$('#lerr').textContent=e.message}};
  $('#go').onclick=go;$('#pin').onkeydown=e=>{if(e.key=='Enter')go()};
}
async function load(){
  try{S=await api('/api/settings')}catch(e){return}
  render();
}
function holdRow(c){const sym=c.entry.split(':')[0],h=(S.portfolio_holdings||{})[sym]||[];
  return `<div class="row" style="gap:6px"><div style="width:52px;font-weight:600">${esc(sym.toUpperCase())}</div>
   <input class="hold" data-hq="${esc(sym)}" inputmode="decimal" placeholder="Quantity" value="${h[0]??''}" style="flex:1;min-width:0">
   <input class="hold" data-hc="${esc(sym)}" inputmode="decimal" placeholder="Paid $ (opt.)" value="${h[1]??''}" style="flex:1;min-width:0"></div>`}
function portfolioRows(){
  const on=S.portfolio=='on',priv=S.portfolio_private!='off';
  return `<h2>Portfolio</h2><div class="card">
   <div class="row"><div class="grow">Show portfolio<div class="name" style="white-space:normal">After the coins. Turns off at every power-up.</div></div>
     <label class="switch"><input type="checkbox" id="pf" ${on?'checked':''}><span></span></label></div>
   <div class="row"><div class="grow">Private<div class="name" style="white-space:normal">No dollar amounts, just %. Turns back on at every power-up.</div></div>
     <label class="switch"><input type="checkbox" id="pfpriv" ${priv?'checked':''}><span></span></label></div>
   ${priv?`<div class="row"><div class="grow">Private shows</div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('portfolio_pct',[['24h','24-hour %'],['total','Total % (cost)']])}</div>`:''}
   <div class="row"><div class="grow">Holdings<div class="name" style="white-space:normal">How many you hold, and optionally the total dollars you paid (for the total %). Stored only on the Pi.</div></div></div>
   ${S.coins.map(holdRow).join('')}
  </div>`}
function holdingsString(){
  const out=[];document.querySelectorAll('[data-hq]').forEach(q=>{const sym=q.dataset.hq,
    qty=q.value.trim().replace(/,/g,''),c=document.querySelector(`[data-hc="${sym}"]`),cost=c?c.value.trim().replace(/[$,]/g,''):'';
    if(qty&&+qty>0)out.push(sym+':'+qty+(cost?':'+cost:''))});return out.join(',')}
function coinRow(c,i,n){
  const img=c.image?`<img src="${esc(c.image)}" alt="">`:'<div class="ph"></div>';
  const sym=c.entry.split(':')[0], fav=(S.featured||[]).includes(sym);
  const lb='style="background:none;border:0;padding:0;font:inherit;color:var(--accent);cursor:pointer;text-align:left;white-space:nowrap"';
  const sub=(c.custom_icon?`Your picture · <a href="#" class="link" data-reset="${i}">Reset</a>`:esc(c.name||c.entry))
    +`</div><div style="font-size:13px"><button ${lb} data-pic="${i}">Change picture</button>`;
  return `<div class="row"><button class="pic" data-pic="${i}" aria-label="Change icon">${img}</button>
  <div class="grow"><div class="sym">${esc(c.symbol)}</div><div class="name">${sub}</div></div>
  <button class="btn star ${fav?'on':''}" data-star="${i}" aria-label="Feature">★</button>
  <button class="btn" data-up="${i}" ${i==0?'disabled':''} aria-label="Move up">↑</button>
  <button class="btn" data-down="${i}" ${i==n-1?'disabled':''} aria-label="Move down">↓</button>
  <button class="btn del" data-del="${i}" aria-label="Remove">✕</button></div>`;
}
function seg(key,opts){return `<div class="seg" data-seg="${key}">${opts.map(([v,l])=>`<button data-v="${v}" class="${S[key]==v?'on':''}">${l}</button>`).join('')}</div>`}
function focusHint(){const h=$('#focushint');if(!h)return;
  const syms=S.coins.map(c=>c.entry.split(':')[0]);
  h.hidden=!(S.focus=='on'&&!(S.featured||[]).some(f=>syms.includes(f)))}
const SCREEN_LABELS={clock:'Clock',weather:'Weather',feargreed:'Fear &amp; Greed index',indices:'Market indices',metals:'Gold, silver &amp; oil',
  news:'News headlines',videos:'YouTube videos',sports:'Sports scores',arcade:'Arcade animations',
  watchlist:'Watchlist (stocks, funds, futures)',odds:'Prediction markets',flights:'Flights (tracked &amp; overhead)'};
function screenOrder(){  // enabled screens in their saved order, then the others
  const all=(S.screen_names||Object.keys(SCREEN_LABELS)).filter(k=>k!='coins');
  const o=(S.screen_order||[]).filter(k=>all.includes(k));
  for(const k of S.screens)if(all.includes(k)&&!o.includes(k))o.push(k);
  for(const k of all)if(!o.includes(k))o.push(k);
  return S.screen_order=o;
}
function saveScreens(order,on){S.screens=[...order.filter(k=>on.has(k)),...(on.has('coins')?['coins']:[])];save();render()}
function arcadeRows(){
  return `<h2>Arcade animations</h2><div class="card">
   <div class="row"><div class="grow">Scenes per cycle<div class="name" style="white-space:normal">Chase, power pellet, cherries, sweethearts, ghost snack and the giant take turns, about 5 seconds each.</div></div>
    <select id="arcn">${[1,2,3,4,5,6].map(n=>`<option ${S.arcade_per_cycle==n?'selected':''}>${n}</option>`).join('')}</select></div>
  </div>`;
}
function flightRows(){
  const st=S.flights_status||{};
  const label={air:'In the air',landed:'Landed',ground:'On the ground',lost:'No signal right now',waiting:'Not departed yet',checking:'Checking…'};
  const line=f=>{const x=st[f];
    const msg=!x?'<span class="name">Checked when you save</span>'
      :x.error?`<span style="color:#ff6b5e">⚠ ${esc(x.error)}</span>`
      :`<span style="color:${x.status=='landed'?'#3ad07a':x.status=='air'?'var(--text)':'#f5b400'}">${label[x.status]||esc(x.status)}${x.route?' · '+esc(x.route):''}${x.place&&x.status=='air'?' · over '+esc(x.place):''}</span>`;
    const on=(S.flights_star||[]).includes(f);
    return `<div class="row"><div class="grow" style="min-width:0"><div style="font:13px ui-monospace,monospace">${esc(f)}${x&&x.callsign&&x.callsign!=f?` <span class="name">(${esc(x.callsign)})</span>`:''}</div><div style="font-size:13px">${msg}</div></div>
     <button class="btn" data-fstar="${esc(f)}" aria-pressed="${on}" aria-label="${on?'Stop highlighting':'Highlight'} ${esc(f)}" style="width:44px;font-size:22px;color:${on?'#f5b400':'var(--muted)'}">${on?'★':'☆'}</button></div>`};
  const air=a=>`<div class="row" data-air="${a.icao}" style="cursor:pointer"><img src="/api/airline-badge?code=${a.icao}&iata=${a.iata||''}&v=${a.custom?Date.now():0}" alt="" style="width:32px;height:32px;border-radius:6px;image-rendering:pixelated">
    <div class="grow" style="min-width:0">${esc(a.name||a.icao)}<div class="name">${a.custom?'Your picture':'Code tile'} · tap to ${a.custom?'change':'use your own'}</div></div>
    ${a.custom?`<button class="btn del" data-airreset="${a.icao}" aria-label="Back to the code tile">↺</button>`:''}</div>`;
  return `<h2>Flights</h2><div class="card">
   <div class="row" style="display:block"><div>Track flights<div class="name" style="white-space:normal">Flight numbers to follow, one per line, up to 40 (e.g. AA1234 or UA 512). With more than 4, the panel shows only the ones flying or just landed. With 2 or more, the TV shows them all on one board. Tap ☆ to highlight a flight you're waiting on: it gets its own full screen on the TV, stays on the panel, and only highlighted flights pop up when they take off or land. The panel shows the route, where the plane is, an estimated arrival time, and LANDED once it's down. A regional flight that never shows up may fly under its own callsign: enter that instead (FlightAware shows it, e.g. ENY3456).</div></div>
    ${feedBox('ftrack',S.flights_track)}</div>
   ${(S.flights_track||[]).map(line).join('')}
   <div class="row"><div class="grow">Planes overhead<div class="name" style="white-space:normal">The closest planes in the air near the weather location below.</div></div>
    <label class="switch"><input type="checkbox" id="fover" ${S.flights_overhead!='off'?'checked':''}><span></span></label></div>
   ${S.flights_overhead!='off'?`<div class="row"><div class="grow">Within</div>
    <select id="fradius">${[3,5,10,15,25,35,50,100].map(n=>`<option value="${n}" ${S.flights_radius==n?'selected':''}>${n} mi</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Planes per cycle</div>
    <select id="fper">${[1,2,3,4,5].map(n=>`<option ${S.flights_per_cycle==n?'selected':''}>${n}</option>`).join('')}</select></div>`:''}
  </div>
  <h2>Airline pictures</h2><div class="card">${(S.airlines||[]).map(air).join('')}
   <div class="row"><input id="aircode" placeholder="Other airline code, e.g. AM or AMX" maxlength="3" autocapitalize="characters" style="flex:1;min-width:0">
    <button class="btn" id="airadd" style="width:auto;padding:0 12px">Choose picture</button></div></div>
  <p class="hint">Each airline gets a colored tile with its code. Tap one to use your own picture instead
   (${isTV()?'shown full size on the TV':"it's shown 16×16 on the panel"}). Airlines that fly by or that you track are added here too. A square picture with a plain background looks best.</p>
  <p class="hint">Data: airplanes.live (adsb.fi as backup), adsbdb.com routes, OpenStreetMap place names. Free for personal use; checked only while this screen is on. Arrival times are estimates from distance and speed.</p>`;
}
function pickAirline(code){
  const f=$('#file');f.value='';
  f.onchange=async()=>{
    const file=f.files[0];if(!file)return;
    try{
      const bmp=await createImageBitmap(file);const k=Math.min(1,256/Math.max(bmp.width,bmp.height));
      const cv=document.createElement('canvas');cv.width=Math.round(bmp.width*k);cv.height=Math.round(bmp.height*k);
      cv.getContext('2d').drawImage(bmp,0,0,cv.width,cv.height);
      const blob=await new Promise(r=>cv.toBlob(r,'image/png'));
      const r=await fetch('/api/airline-icon?code='+encodeURIComponent(code),{method:'POST',headers:{'Content-Type':'image/png'},body:blob});
      if(r.status==401)return showLogin();
      if(!r.ok)throw new Error((await r.json()).error);
      toast('New picture for '+code);load();
    }catch(e){toast(e.message||'Upload failed',true)}
  };
  f.click();
}
function oddsRows(){
  const st=S.odds_status||{};
  const line=e=>{const x=st[e];
    const msg=x==null?'<span class="name">Not checked yet</span>'
      :x.ok?`<span style="color:#3ad07a">✓ ${esc(x.title)}${x.closed?' (closed)':''}</span>`
      :`<span style="color:#ff6b5e">⚠ ${esc(x.error)}${x.had?' (showing the last good odds)':''}</span>`;
    return `<div class="row"><div class="grow" style="min-width:0"><div style="overflow:hidden;text-overflow:ellipsis;font:13px ui-monospace,monospace">${esc(e)}</div><div style="font-size:13px">${msg}</div></div></div>`};
  return `<h2>Prediction markets</h2><div class="card">
   <div class="row" style="display:block"><div>Events<div class="name" style="white-space:normal">Paste Polymarket event links (polymarket.com/event/…) or Kalshi market links (kalshi.com/markets/…), one per line, up to 10. The panel shows the question and the two leading outcomes with their odds as a percentage. Display only.</div></div>
    ${feedBox('omk',S.odds_markets)}</div>
   ${(S.odds_markets||[]).map(line).join('')}
   <div class="row"><div class="grow">Markets per cycle</div><select id="oper">${[1,2,3,4,5,6,8,10].map(k=>`<option ${S.odds_per_cycle==k?'selected':''}>${k}</option>`).join('')}</select></div>
   <div class="row"><div class="name" style="white-space:normal">Checked every 5 minutes. Questions scroll at the news screen's speed.</div></div>
  </div>`;
}
function watchlistRows(){
  const st=S.watchlist_status||{};
  const line=e=>{const sym=e.split(':')[0],x=st[sym];
    const msg=x==null?'<span class="name">Not checked yet</span>'
      :x.ok?`<span style="color:#3ad07a">✓ ${esc(x.name||sym)}${x.kind=='MUTUALFUND'?' · NAV':''}</span>`
      :`<span style="color:#ff6b5e">⚠ ${esc(x.error)}${x.had?' (showing the last good price)':''}</span>`;
    return `<div class="row"><div class="grow" style="min-width:0"><div style="font:13px ui-monospace,monospace">${esc(e)}</div><div style="font-size:13px">${msg}</div></div></div>`};
  const n=(S.watchlist||[]).length;
  return `<h2>Watchlist</h2><div class="card">
   <div class="row" style="display:block"><div>Symbols<div class="name" style="white-space:normal">Yahoo Finance symbols, one per line, up to 20: stocks (AAPL), ETFs (SPY), mutual funds (VTSAX) and futures (ES=F). Add a short panel name after a colon: <code>CL=F:WTI</code>.</div></div>
    ${feedBox('wlist',S.watchlist).replace('rows="','placeholder="AAPL\nVTSAX\nES=F:S&amp;P" rows="')}</div>
   ${(S.watchlist||[]).map(line).join('')}
   <div class="row"><div class="grow">Add a pack<div class="name" style="white-space:normal">Adds the group's symbols to the list (skipping ones already on it).</div></div>
    <select id="wpack"><option value="">Choose…</option>${(S.watchlist_packs||[]).map((p,i)=>`<option value="${i}">${esc(p.name)}</option>`).join('')}</select></div>
   ${n?'':'<p class="hint err" style="margin:8px 0">The watchlist is empty, so its screen is skipped.</p>'}
   <div class="row"><div class="grow">Symbols per cycle<div class="name" style="white-space:normal">They take turns across cycles. With List view on, list pages of the whole watchlist follow.</div></div>
    <select id="wper">${[1,2,3,4,5,6,8,10,15,20].map(k=>`<option ${S.watchlist_per_cycle==k?'selected':''}>${k}</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Refresh every</div><select id="wref">${[5,10,15,30].map(k=>`<option value="${k}" ${S.watchlist_refresh==k?'selected':''}>${k} minutes</option>`).join('')}</select></div>
   <div class="row"><div class="name" style="white-space:normal">Mutual funds show their daily NAV and a one-month chart. Prices more than 90 minutes old (overnight, weekends) are tagged CLOSED. Futures and indices show plain numbers, not dollars.</div></div>
  </div>`;
}
function videosRows(){
  const st=S.videos_status||{};
  const line=c=>{const x=st[c];
    const msg=x==null?'<span class="name">Not checked yet</span>'
      :x.ok?`<span style="color:#3ad07a">✓ ${esc(x.name)}</span>`:`<span style="color:#ff6b5e">⚠ ${esc(x.error)}</span>`;
    return `<div class="row"><div class="grow" style="min-width:0"><div style="overflow:hidden;text-overflow:ellipsis;font:13px ui-monospace,monospace">${esc(c)}</div><div style="font-size:13px">${msg}</div></div></div>`};
  return `<h2>YouTube videos</h2><div class="card">
   <div class="row" style="display:block"><div>Channels<div class="name" style="white-space:normal">Paste channel links (youtube.com/@name), one per line. New uploads are checked every 30 minutes.</div></div>
    <textarea id="ytch" rows="${Math.max(3,(S.videos_channels||[]).length+1)}" wrap="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://www.youtube.com/@channel"
     style="width:100%;margin-top:8px;padding:10px;border-radius:10px;border:1px solid var(--line);background:#0f1216;color:var(--text);font:13px ui-monospace,monospace">${esc((S.videos_channels||[]).join('\n'))}</textarea></div>
   ${(S.videos_channels||[]).map(line).join('')}
   <div class="row"><div class="grow">Videos per cycle</div><select id="vper">${[1,2,3,4,5,6,8,10].map(n=>`<option ${S.videos_per_cycle==n?'selected':''}>${n}</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Only videos from the last</div><select id="vage">${[1,2,3,5,7,14,30].map(n=>`<option value="${n}" ${S.videos_max_age_days==n?'selected':''}>${n} day${n>1?'s':''}</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Skip Shorts</div><label class="switch"><input type="checkbox" id="vshorts" ${S.videos_skip_shorts!='off'?'checked':''}><span></span></label></div>
   <div class="row"><div class="name" style="white-space:normal">Titles scroll at the news screen's speed.</div></div>
  </div>`;
}
function feedBox(id,list){return `<textarea id="${id}" rows="${Math.max(3,(list||[]).length)}" wrap="off" autocapitalize="off" autocorrect="off" spellcheck="false"
     style="width:100%;margin-top:8px;padding:10px;border-radius:10px;border:1px solid var(--line);background:#0f1216;color:var(--text);font:13px ui-monospace,monospace">${esc((list||[]).join('\n'))}</textarea>`}
function newsRows(){
  const none=S.news_crypto!='on'&&S.news_general!='on'&&S.news_politics!='on';
  return `<h2>News headlines</h2><div class="card">
   <div class="row"><div class="grow">Crypto news<div class="name" style="white-space:normal">CoinDesk, Cointelegraph and the like.</div></div>
     <label class="switch"><input type="checkbox" id="ncrypto" ${S.news_crypto=='on'?'checked':''}><span></span></label></div>
   ${S.news_crypto=='on'?`<div class="row" style="display:block;border-top:0;padding-top:0"><div class="name" style="white-space:normal">RSS or Atom URLs, one per line.</div>${feedBox('feeds',S.news_feeds)}</div>`:''}
   <div class="row"><div class="grow">General news<div class="name" style="white-space:normal">Top stories, politics, business and world (NPR, BBC by default).</div></div>
     <label class="switch"><input type="checkbox" id="ngeneral" ${S.news_general=='on'?'checked':''}><span></span></label></div>
   ${S.news_general=='on'?`<div class="row" style="display:block;border-top:0;padding-top:0"><div class="name" style="white-space:normal">RSS or Atom URLs, one per line. Each feed is checked every 15 minutes.</div>${feedBox('gfeeds',S.news_general_feeds)}</div>`:''}
   <div class="row"><div class="grow">Politics<div class="name" style="white-space:normal">AP, Reuters, NPR, Politico, MS NOW and Fox News by default.</div></div>
     <label class="switch"><input type="checkbox" id="npolitics" ${S.news_politics=='on'?'checked':''}><span></span></label></div>
   ${S.news_politics=='on'?`<div class="row" style="display:block;border-top:0;padding-top:0"><div class="name" style="white-space:normal">RSS or Atom URLs, one per line, up to 8.</div>${feedBox('pfeeds',S.news_politics_feeds)}</div>`:''}
   ${none?'<p class="hint err" style="margin:8px 0">All news groups are off, so the news screen is skipped.</p>':''}
   <div class="row"><div class="grow">Headlines per cycle</div><select id="nper">${[1,2,3,4,5,6,8,10].map(n=>`<option ${S.news_per_cycle==n?'selected':''}>${n}</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Scroll speed</div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('news_speed',[['slow','Slow'],['normal','Normal'],['fast','Fast']])}</div>
  </div>`;
}
const lg=k=>S.sports.find(l=>l.key==k);
function sportsSection(){
  const on=(S.sports||[]).filter(l=>l.in_season), off=(S.sports||[]).filter(l=>!l.in_season);
  return `<h2>Sports</h2><div class="card" style="margin-bottom:12px">
    <div class="row"><div class="grow">Betting lines<div class="name" style="white-space:normal">After each upcoming game: the spread for each team (the moneyline for baseball and hockey) and the over/under, from ESPN. Display only. Off by default.${isTV()?' On the TV: shown under upcoming games on the Scores page and the single dashboard. For every game with a line, turn on the Betting lines page.':''}</div></div>
     <label class="switch"><input type="checkbox" id="sodds" ${S.sports_odds=='on'?'checked':''}><span></span></label></div>
   </div>${on.map(l=>`<div class="card" style="margin-bottom:12px">
    <div class="row"><div class="grow"><span class="sym">${esc(l.name)}</span></div>
     <label class="switch"><input type="checkbox" data-lg="${l.key}" ${l.on?'checked':''}><span></span></label></div>
    ${l.on?`<div class="row"><div class="grow">Top teams<div class="name" style="white-space:normal">${l.rankings?'From the AP poll':'Best records'}</div></div>
     <select data-lgtop="${l.key}">${l.top_choices.map(n=>`<option value="${n}" ${l.top==n?'selected':''}>${n?(l.rankings?'AP Top '+n:'Top '+n):'Off'}</option>`).join('')}</select></div>
    <div class="row" style="flex-wrap:wrap;gap:6px"><div class="grow" style="flex-basis:100%">Favorites<div class="name">Shown with a ★, plus their next game.</div></div>
     ${l.favorites.map(f=>`<span class="chip">★ ${esc(f.abbr)}<button data-unfav="${l.key}/${f.id}" aria-label="Remove">✕</button></span>`).join('')||'<span class="name">None yet</span>'}</div>
    <div class="row" style="border-top:0;padding-top:0"><input type="search" data-teamq="${l.key}" placeholder="Add a team, e.g. ${l.rankings?'alabama':'bills'}" autocomplete="off" autocorrect="off" autocapitalize="off"></div>
    <div id="teams-${l.key}"></div>`:''}
   </div>`).join('')}
   <p class="hint">A game shows if either team is a top team or a favorite: live games first, then finals from the last 24 hours, then each favorite's next game.${off.length?' Out of season (hidden): '+off.map(l=>esc(l.name)).join(', ')+'.':''}</p>`;
}
async function teamSearch(key,q,box){
  try{
    const {teams}=await api('/api/teams?league='+key+'&q='+encodeURIComponent(q));
    if(!teams.length){box.innerHTML='<div class="row"><div class="grow name">No matches</div></div>';return}
    box.innerHTML=teams.map((t,i)=>`<div class="row" data-ti="${i}"><div class="ph" style="background:#${/^[0-9a-f]{6}$/i.test(t.color||'')?t.color:'444'}"></div>
      <div class="grow"><div class="sym">${esc(t.abbr)}</div><div class="name">${esc(t.name)}</div></div><div class="add">＋</div></div>`).join('');
    box.onclick=e=>{const r=e.target.closest('[data-ti]');if(!r)return;const t=teams[+r.dataset.ti],l=lg(key);
      if(l.favorites.some(f=>f.id==t.id))return toast('Already a favorite');
      l.favorites.push({id:t.id,abbr:t.abbr});toast('Added '+t.abbr);save(0);render()};
  }catch(e){if(e.message!='login')box.innerHTML=`<div class="row"><div class="grow err">${esc(e.message)}</div></div>`}
}
function hourSel(id,val){return `<select id="${id}">${[...Array(24).keys()].map(h=>`<option value="${h}" ${h==val?'selected':''}>${(h%12||12)+(h<12?' am':' pm')}</option>`).join('')}</select>`}
const TV_FEEDS={flights:'flights',tracked:'flights',crypto:'coins',chart:'coins',heatmap:'coins',weather:'weather',sunmoon:'weather',news:'news',feargreed:'feargreed',scores:'sports'};
function isTV(){return S.device=='tv'}
function tvOrder(){const all=(S.tv_page_names||[]).map(x=>x[0]);const o=(S.tv_order||[]).filter(k=>all.includes(k));
  for(const k of S.tv_pages||[])if(all.includes(k)&&!o.includes(k))o.push(k);for(const k of all)if(!o.includes(k))o.push(k);return S.tv_order=o}
function shows(k){  // does this Pi use screen k's settings? (LED: the screen is on; TV: a page needs it)
  if(!isTV())return S.screens.includes(k);
  if(S.tv_mode=='single'&&['flights','coins','weather','sports','news'].includes(k))return true;
  return (S.tv_pages||[]).some(p=>TV_FEEDS[p]==k)}
function tvRows(){const names=Object.fromEntries(S.tv_page_names||[]);const o=tvOrder();
  const off=S.tv_off_hours?S.tv_off_hours.split('-').map(Number):null;
  return `<h2>TV dashboard</h2><div class="card">
   <div class="row"><div class="grow">Dashboard on<div class="name" style="white-space:normal">${S.tv_power=='off'?'Off: the TV screen is black and nothing is downloaded. This settings page and anything else on the Pi keep running.':'Turn off to blank the screen and stop all downloads until you turn it back on.'}</div></div>
    <label class="switch"><input type="checkbox" id="tvpower" ${S.tv_power!='off'?'checked':''}><span></span></label></div>
   <div class="row"><div class="grow">Off every night<div class="name" style="white-space:normal">Turns itself off and back on at set hours.</div></div>
    <label class="switch"><input type="checkbox" id="tvsched" ${off?'checked':''}><span></span></label></div>
   ${off?`<div class="row" style="border-top:0;padding-top:0"><div class="grow">Off at</div>${hourSel('tvofrom',off[0])}<div>on at</div>${hourSel('tvoto',off[1])}</div>`:''}
   <div class="row"><div class="grow">Mode<div class="name" style="white-space:normal">${S.tv_mode=='single'?'Everything on one screen. Columns trade places now and then so nothing burns in.':'One full-screen page at a time, with a crawl of prices and headlines along the bottom.'}</div></div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('tv_mode',[['cycle','Cycle pages'],['single','Single dashboard']])}</div>
   ${S.tv_mode!='single'?`<div class="row"><div class="grow">Seconds per page</div>
    <select id="tvsecs">${[...new Set([10,15,20,30,45,60,+S.tv_seconds])].sort((a,b)=>a-b).map(n=>`<option ${S.tv_seconds==n?'selected':''}>${n}</option>`).join('')}</select></div>`:''}
   <div class="row"><div class="grow">Flight pop-up<div class="name" style="white-space:normal">A flight you track takes over the screen for 30 seconds when it takes off or lands.</div></div>
    <label class="switch"><input type="checkbox" id="tvpop" ${S.tv_flight_popup!='off'?'checked':''}><span></span></label></div>
   <div class="row"><div class="grow">Arcade look</div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('tv_arcade_style',[['led','LED dots'],['pixels','Crisp pixels']])}</div></div>
  ${(S.tv_pages||[]).includes('flightmap')?mapRows():''}
  ${S.tv_mode!='single'?`<h2>TV pages</h2><div class="card">${o.map((k,i)=>`<div class="row"><div class="grow">${esc(names[k]||k)}</div>
     <button class="btn" data-tup="${k}" ${i==0?'disabled':''} aria-label="Move up">↑</button>
     <button class="btn" data-tdown="${k}" ${i==o.length-1?'disabled':''} aria-label="Move down">↓</button>
     <label class="switch"><input type="checkbox" data-tvpage="${k}" ${(S.tv_pages||[]).includes(k)?'checked':''}><span></span></label></div>`).join('')}</div>
  <p class="hint">Shown in this order. A page with nothing to show right now (no planes nearby, no games today) is skipped. Your coins, flights, news, sports and weather settings below feed the pages.</p>`:''}`}
function mapRows(){const [e,n]=S.tv_map_pan||[0,0],moved=e||n;
  const btn=(d,label,txt)=>`<button class="btn" data-pan="${d}" aria-label="${label}" style="width:56px;height:48px;font-size:22px">${txt}</button>`;
  return `<h2>Flight map</h2><div class="card">
   <div class="row"><div class="grow">Zoom<div class="name" style="white-space:normal">Miles from the center to the outer ring.</div></div>
    <select id="mapr">${(S.tv_map_radii||[5,10,15,20,25,50]).map(r=>`<option value="${r}" ${S.tv_map_radius==r?'selected':''}>${r} mi</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Look</div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('tv_map_style',[['dark','Dark'],['light','Light']])}</div>
   <div class="row"><div class="grow">Home<div class="name" style="white-space:normal">${S.tv_map_home?`Your address (${esc(S.tv_map_home)}) · <a href="#" class="link" id="maphr">Use the weather location</a>`:'The weather location. Enter your address so the map centers on your house.'}</div></div></div>
   <div class="row" style="border-top:0;padding-top:0;gap:8px"><label for="maph" style="position:absolute;left:-9999px">Home address</label>
    <input id="maph" placeholder="Street address, or lat, lon" style="flex:1;min-width:0"><button class="btn" id="maphf" style="width:auto;padding:0 14px">Find</button></div>
   <div id="maphres"></div>
   <div class="row"><div class="grow">Move the map<div class="name" style="white-space:normal">${moved?`Centered ${Math.abs(n)} mi ${n>=0?'north':'south'}, ${Math.abs(e)} mi ${e>=0?'east':'west'} of home.`:'Centered on home.'}</div></div></div>
   <div class="row" style="border-top:0;padding-top:0;justify-content:center;gap:10px">${btn('w','Move west','◀')}${btn('n','Move north','▲')}${btn('s','Move south','▼')}${btn('e','Move east','▶')}
    <button class="btn" id="mapc" style="width:auto;padding:0 14px" ${moved?'':'disabled'}>Home</button></div></div>
  <p class="hint">Each arrow moves the map a quarter of the zoom distance. Map © OpenStreetMap contributors.</p>`}
function saveTvPages(order,on){S.tv_pages=order.filter(k=>on.has(k));save();render()}
function render(){
  const dim=S.dim_hours?S.dim_hours.split('-').map(Number):null;
  app.innerHTML=`<h1>${isTV()?'TV dashboard':'Ticker'}</h1>
  ${isTV()?tvRows():''}
  <h2>Coins</h2><div class="card" id="coins">${S.coins.map((c,i)=>coinRow(c,i,S.coins.length)).join('')}</div>
  <p class="hint">★ = featured: gets a big-picture screen before its price. <b>Change picture</b> uses your own art for a coin${isTV()?' (shown full size on the TV)':''}; a square picture works best.</p>
  <div class="card"><div class="row"><div class="grow">Focus<div class="name" style="white-space:normal">Show only ★ coins. Clock, Fear &amp; Greed and indices keep running.</div></div>
   <label class="switch"><input type="checkbox" id="focus" ${S.focus=='on'?'checked':''}><span></span></label></div></div>
  <p class="hint err" id="focushint" hidden>Focus is on but no coins are starred, so all coins are shown. Tap ★ on a coin.</p>
  ${portfolioRows()}
  <input type="file" id="file" accept="image/*" hidden>
  <h2>Add a coin</h2><input id="q" type="search" placeholder="Search name or ticker, e.g. cardano" autocomplete="off" autocorrect="off" autocapitalize="off">
  <div class="card" id="results" style="margin-top:8px"></div>
  ${isTV()?'':`<h2>Screens</h2><div class="card">
   ${screenOrder().map((k,i,a)=>`<div class="row"><div class="grow">${SCREEN_LABELS[k]}</div>
     <button class="btn" data-sup="${k}" ${i==0?'disabled':''} aria-label="Move up">↑</button>
     <button class="btn" data-sdown="${k}" ${i==a.length-1?'disabled':''} aria-label="Move down">↓</button>
     <label class="switch"><input type="checkbox" data-screen="${k}" ${S.screens.includes(k)?'checked':''}><span></span></label></div>`).join('')}
   <div class="row"><div class="grow">Crypto prices<div class="name" style="white-space:normal">Your coins, at the end of each cycle. Off = no coin screens and no CoinGecko calls (unless the indices use CoinGecko).</div></div>
     <label class="switch"><input type="checkbox" data-screen="coins" ${S.screens.includes('coins')?'checked':''}><span></span></label></div>
   ${S.screens.includes('indices')?`<div class="row"><div class="grow">Indices from<div class="name" style="white-space:normal">${S.indices_source=='yahoo'?'Real index values incl. the Dow. Unofficial source; may stop working.':'Tokenized S&amp;P 500 and Nasdaq funds. No extra CoinGecko calls.'}</div></div>
     <select id="isrc"><option value="coingecko" ${S.indices_source!='yahoo'?'selected':''}>CoinGecko</option><option value="yahoo" ${S.indices_source=='yahoo'?'selected':''}>Yahoo</option></select></div>
   <div class="row"><div class="grow">Layout<div class="name" style="white-space:normal">${S.indices_style=='compact'?'All indices on one screen, small charts.':'One screen per index: level, change, and the day\'s chart against yesterday\'s close.'}</div></div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('indices_style',[['charts','Big charts'],['compact','Compact']])}</div>
   ${S.indices_style=='compact'?`<div class="row"><div class="grow">Also show $ / point change<div class="name" style="white-space:normal">${S.indices_source=='yahoo'
     ?'Flips from % to the change in index points halfway through.'
     :'Flips from % to the $ change halfway through. S&amp;P and Nasdaq are tokenized-fund prices ($ per share, not index points); switch the source to Yahoo for real points. The Dow is always points.'}</div></div>
     <label class="switch"><input type="checkbox" id="iview" ${S.indices_view=='both'?'checked':''}><span></span></label></div>`:''}`:''}
  </div>`}
  ${shows('news')?newsRows():''}
  ${!isTV()&&S.screens.includes('videos')?videosRows():''}
  ${!isTV()&&S.screens.includes('arcade')?arcadeRows():''}
  ${!isTV()&&S.screens.includes('watchlist')?watchlistRows():''}
  ${!isTV()&&S.screens.includes('odds')?oddsRows():''}
  ${shows('flights')?flightRows():''}
  ${isTV()?'':`<p class="hint">Shown in this order at the start of each cycle, then your coins (if Crypto prices is on). If everything is off, the coins show. The weather screen uses the location below.</p>`}
  ${shows('sports')?sportsSection():''}
  <h2>Weather on the clock</h2><div class="card">
   <div class="row"><div class="grow">Location<div class="name" id="wplace">${esc(S.weather_place||(S.weather_lat+', '+S.weather_lon))}</div></div></div>
   <div class="row" style="border-top:0;padding-top:0;gap:8px">
     <input id="zip" type="search" inputmode="text" placeholder="ZIP code or city" autocomplete="postal-code" style="flex:1">
     <button class="btn" id="zipgo" style="width:auto;padding:0 14px">Find</button></div>
   <div id="places"></div>
   <div class="row"><div class="grow">More cities<div class="name" style="white-space:normal">Each gets its own weather screen after the main one (up to 4).</div></div></div>
   ${(S.weather_extra||[]).map((e,i)=>`<div class="row" style="border-top:0"><div class="grow">${esc(e.split('|')[0])}</div><button class="btn" data-xdel="${i}" style="width:auto;padding:0 12px">Remove</button></div>`).join('')}
   ${(S.weather_extra||[]).length<4?`<div class="row" style="border-top:0;padding-top:0;gap:8px">
     <input id="xzip" type="search" inputmode="text" placeholder="Add a city or ZIP" style="flex:1">
     <button class="btn" id="xzipgo" style="width:auto;padding:0 14px">Add</button></div>
   <div id="xplaces"></div>`:''}
   <div class="row"><div class="grow">Temperature</div><div style="width:120px">${seg('temp_unit',[['F','°F'],['C','°C']])}</div></div>
  </div>
  ${isTV()?'':`<h2>Display</h2><div class="card">
   <div class="row"><div class="grow">Layout</div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('layout',[['classic','Icons'],['chart','Chart'],['mix','Mix']])}</div>
   <div class="row"><div class="grow">Brightness</div><div class="val" id="bv">${S.brightness}%</div></div>
   <div class="row" style="border-top:0;padding-top:0"><input type="range" id="bright" min="5" max="100" value="${S.brightness}"></div>
   <div class="row"><div class="grow">Seconds per coin</div><div class="val" id="sv">${S.sleep}s</div></div>
   <div class="row" style="border-top:0;padding-top:0"><input type="range" id="sleep" min="2" max="30" value="${S.sleep}"></div>
   <div class="row"><div class="grow">List view<div class="name" style="white-space:normal">Adds a summary list after the coins each cycle: symbol and price, green if up for the day, red if down.</div></div>
    <label class="switch"><input type="checkbox" id="listview" ${S.list_view!='off'?'checked':''}><span></span></label></div>
   ${S.list_view!='off'?`<div class="row" style="border-top:0;padding-top:0">${seg('list_view',[['4','4 coins'],['5','5 coins (smaller)']])}</div>
   <div class="row"><div class="grow">Seconds per page</div><div class="val" id="lpv">${S.list_page_seconds}s</div></div>
   <div class="row" style="border-top:0;padding-top:0"><input type="range" id="lpage" min="2" max="30" value="${S.list_page_seconds}"></div>`:''}
   <div class="row"><div class="grow">Transition<div class="name" style="white-space:normal">How one screen changes to the next.</div></div></div>
   <div class="row" style="border-top:0;padding-top:0">${seg('transition',[['scroll','Scroll'],['slide','Slide'],['none','None']])}</div>
  </div>
  <h2>Night dimming</h2><div class="card">
   <div class="row"><div class="grow">Dim at night</div><label class="switch"><input type="checkbox" id="dim" ${dim?'checked':''}><span></span></label></div>
   ${dim?`<div class="row"><div class="grow">From</div>${hourSel('dfrom',dim[0])}<div>to</div>${hourSel('dto',dim[1])}</div>
   <div class="row"><div class="grow">Night brightness</div><div class="val" id="dbv">${S.dim_brightness}%</div></div>
   <div class="row" style="border-top:0;padding-top:0"><input type="range" id="dbright" min="1" max="60" value="${S.dim_brightness}"></div>`:''}
  </div>`}
  <h2>Prices</h2><div class="card">
   <div class="row"><div class="grow">Currency</div><select id="cur">${['usd','eur','gbp','cad','aud','jpy'].map(c=>`<option ${S.currency==c?'selected':''}>${c}</option>`).join('')}</select></div>
   <div class="row"><div class="grow">Refresh prices every</div><select id="rr">${[['auto','Auto'],['60','1 min'],['120','2 min'],['180','3 min'],['300','5 min'],['600','10 min'],['900','15 min'],['1800','30 min']].map(([v,l])=>`<option value="${v}" ${String(S.refresh_rate)==v?'selected':''}>${l}</option>`).join('')}</select></div>
   ${usageRow()}
  </div>
  <p class="hint">Changes show on the ticker within a few seconds.${S.pin_set?'':' <span class="err">No PIN set: anyone on your Wi-Fi can change this. Add WEB_PIN to settings.env.</span>'}</p>
  <h2>Status</h2><div class="card" id="status"><div class="row"><div class="grow name">Loading…</div></div></div>
  <h2>Software</h2><div class="card" id="software"></div><div id="swhint"></div>`;
  bind();
  loadStatus();
}
// ----- status + software update -----
let statusTimer=null;
const dur=s=>{s=Math.max(0,Math.round(s));const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);
  return d?`${d} d ${h} h`:h?`${h} h ${m} min`:m?`${m} min`:`${s} s`};
const ago=(t,now)=>t?(now-t<45?'just now':dur(now-t)+' ago'):'never';
function statusRows(st){
  const t=st.ticker,now=st.now,rows=[];
  const row=(l,v,cls='')=>`<div class="row"><div class="grow">${l}</div><div class="val ${cls}" style="min-width:0;text-align:right">${v}</div></div>`;
  if(t){
    rows.push(row('Last price update', t.last_success?esc(ago(t.last_success,now)):'not yet', t.stale||!t.last_success&&t.last_error?'err':''));
    if(t.stale)rows.push(`<div class="row" style="border-top:0;padding-top:0"><div class="grow name err" style="white-space:normal">Showing the last good prices (red dot on the panel).</div></div>`);
    rows.push(row('Ticker running for',esc(dur(now-t.started_at))));
  }
  if(st.system_uptime!=null)rows.push(row('Pi up for',esc(dur(st.system_uptime))));
  if(st.temp!=null){const c=st.temp,p=st.temp_peak,f=x=>Math.round(x)+'°C';
    const lvl=c>=80?'too hot, slowing down':c>=70?'warm':'good';
    rows.push(row('Pi temperature',esc(f(c)+' · '+lvl+(p&&p[1]>c+2?' · peak today '+f(p[1]):'')),c>=70?'err':''))}
  const th=st.throttled;
  if(th&&(th.now.length||th.since_boot.length)){const what=a=>[a.includes('hot')||a.includes('throttled')?'overheated':'',a.includes('low_power')?'low power from the power supply':''].filter(Boolean).join(' and ');
    rows.push(`<div class="row" style="border-top:0;padding-top:0"><div class="grow name err" style="white-space:normal">${th.now.length?'Right now: '+esc(what(th.now)||'slowed down')+'.':'Since it started, the Pi has '+esc(what(th.since_boot)||'slowed itself down')+' at least once.'}${(th.now.concat(th.since_boot)).includes('low_power')?' Use the official 5.1V 3A supply.':' Check the fan is spinning and the vents are clear.'}</div></div>`)}
  const w=st.wifi;
  rows.push(row('Wi-Fi signal',w?esc(`${w.label[0].toUpperCase()+w.label.slice(1)}${w.dbm!=null?' · '+w.dbm+' dBm':' · '+w.quality+'%'}`):'not available',w&&w.label=='weak'?'err':''));
  if(t){
    rows.push(row('Last error',t.last_error?esc(ago(t.last_error_at,now)):'none',t.last_error&&t.stale?'err':''));
    if(t.last_error)rows.push(`<div class="row" style="border-top:0;padding-top:0"><div class="grow name" style="white-space:normal;word-break:break-word">${esc(t.last_error.slice(0,200))}</div></div>`);
  }
  return rows.join('');
}
function softwareRows(u){
  if(!u)return '<div class="row"><div class="grow name">Updates aren\'t available here.</div></div>';
  const v=u.version, busy=u.state=='running'||u.state=='pending';
  const btn=(id,label,cls='')=>`<button class="btn ${cls}" id="${id}" style="width:auto;padding:0 14px" ${busy?'disabled':''}>${label}</button>`;
  const msgCls=['failed','rollback_failed'].includes(u.state)||u.needs_key?'err':'';
  return `<div class="row"><div class="grow">Version<div class="name">${esc(v.commit)} · ${esc(v.date)} · ${esc(v.subject)}</div></div></div>
   <div class="row" style="gap:8px"><div class="grow name ${msgCls}" style="white-space:normal">${esc(busy&&!u.message?'Working…':u.message||'')}</div>
   ${u.can_rollback?btn('rollback','Roll back','del'):''}${btn('update',busy?'Updating…':'Update')}</div>
   <div class="row" style="gap:8px"><div class="grow">Power<div class="name" style="white-space:normal">Shut down before switching the power off, so the SD card stays safe.</div></div>
    <button class="btn" id="pwrr" style="width:auto;padding:0 14px">Restart</button><button class="btn del" id="pwrs" style="width:auto;padding:0 14px">Shut down</button></div>`;
}
function swHint(u){
  if(!u||!u.needs_key)return '';
  return u.deploy_key?`<p class="hint">Add this public key to the GitHub repo under <b>Settings → Deploy keys</b> (read-only), then tap Update again:</p>
   <div class="card"><div class="row"><div class="grow name" style="white-space:normal;word-break:break-all;font-family:ui-monospace,monospace;user-select:all">${esc(u.deploy_key)}</div></div></div>`
   :`<p class="hint">No deploy key on the Pi yet. Over SSH run <b>./install.sh --deploy-key</b>; it prints the key to add on GitHub (see the README).</p>`;
}
async function loadStatus(){
  clearTimeout(statusTimer);
  let st;
  try{st=await api('/api/status')}catch(e){statusTimer=setTimeout(loadStatus,5000);return}  // restarting
  if(!$('#status'))return;
  $('#status').innerHTML=statusRows(st);
  $('#software').innerHTML=softwareRows(st.update);
  $('#swhint').innerHTML=swHint(st.update);
  if($('#update'))$('#update').onclick=async()=>{
    if(!confirm('Update the ticker from GitHub? It restarts, and goes back to this version by itself if the update fails to start.'))return;
    try{await api('/api/update',{});toast('Updating…')}catch(e){if(e.message!='login')toast(e.message,true)}
    loadStatus()};
  const power=async(action,ask,done)=>{if(!confirm(ask))return;
    try{await api('/api/power',{action});toast(done)}catch(e){if(e.message=='login')return;
      if(/fetch|network|load failed/i.test(e.message))toast(done);else toast(e.message,true)}};  // no reply: it's already going down
  if($('#pwrs'))$('#pwrs').onclick=()=>power('shutdown','Shut down the Pi? To start it again, switch the power off and on.',
    'Shutting down. Switch the power off once the green light stops blinking (about 20 seconds).');
  if($('#pwrr'))$('#pwrr').onclick=()=>power('restart','Restart the Pi? It\'s back in about a minute.','Restarting… back in about a minute.');
  if($('#rollback'))$('#rollback').onclick=async()=>{
    if(!confirm('Go back to the previous version ('+st.update.previous+')? The ticker restarts.'))return;
    try{await api('/api/rollback',{});toast('Rolling back…')}catch(e){if(e.message!='login')toast(e.message,true)}
    loadStatus()};
  const busy=st.update&&['running','pending'].includes(st.update.state);
  statusTimer=setTimeout(loadStatus,busy?3000:30000);
}
function save(extra){
  clearTimeout(saveTimer);
  saveTimer=setTimeout(async()=>{
    const body={symbols:S.coins.map(c=>c.entry).join(','),featured:(S.featured||[]).join(','),portfolio:S.portfolio,portfolio_private:S.portfolio_private,portfolio_pct:S.portfolio_pct,...(document.querySelector('[data-hq]')?{portfolio_holdings:holdingsString()}:{}),layout:S.layout,
      screens:S.screens.join(','),indices_source:S.indices_source,indices_style:S.indices_style,indices_view:S.indices_view,temp_unit:S.temp_unit,
      weather_lat:S.weather_lat,weather_lon:S.weather_lon,weather_place:S.weather_place,weather_extra:(S.weather_extra||[]).join(';'),timezone:S.timezone,transition:S.transition,brightness:S.brightness,
      sleep:S.sleep,focus:S.focus,news_feeds:(S.news_feeds||[]).join('\n'),news_general_feeds:(S.news_general_feeds||[]).join('\n'),news_crypto:S.news_crypto,news_general:S.news_general,news_politics:S.news_politics,news_politics_feeds:(S.news_politics_feeds||[]).join('\n'),news_per_cycle:S.news_per_cycle,news_speed:S.news_speed,
      videos_channels:(S.videos_channels||[]).join('\n'),videos_per_cycle:S.videos_per_cycle,arcade_per_cycle:S.arcade_per_cycle,
      watchlist:(S.watchlist||[]).join('\n'),watchlist_refresh:S.watchlist_refresh,watchlist_per_cycle:S.watchlist_per_cycle,
      flights_radius:S.flights_radius,flights_per_cycle:S.flights_per_cycle,flights_overhead:S.flights_overhead,flights_track:(S.flights_track||[]).join('\n'),flights_star:(S.flights_star||[]).filter(f=>(S.flights_track||[]).includes(f)).join(','),
      sports_odds:S.sports_odds,odds_markets:(S.odds_markets||[]).join('\n'),odds_per_cycle:S.odds_per_cycle,videos_max_age_days:S.videos_max_age_days,videos_skip_shorts:S.videos_skip_shorts,
      ...Object.fromEntries((S.sports||[]).flatMap(l=>[['sports_'+l.key,l.on?'on':'off'],['sports_'+l.key+'_top',String(l.top)],
        ['sports_'+l.key+'_favorites',l.favorites.map(f=>f.id+':'+f.abbr).join(',')]])),list_view:S.list_view,list_page_seconds:S.list_page_seconds,dim_hours:S.dim_hours,dim_brightness:S.dim_brightness,currency:S.currency,refresh_rate:S.refresh_rate,coins_meta:pendingMeta,
      ...(isTV()?{tv_mode:S.tv_mode,tv_pages:(S.tv_pages||[]).join(','),tv_seconds:S.tv_seconds,tv_flight_popup:S.tv_flight_popup,tv_power:S.tv_power,tv_off_hours:S.tv_off_hours,tv_arcade_style:S.tv_arcade_style,
        tv_map_radius:S.tv_map_radius,tv_map_style:S.tv_map_style,tv_map_pan:(S.tv_map_pan||[0,0]).join(','),tv_map_home:S.tv_map_home||''}:{})};
    try{await api('/api/settings',body);pendingMeta=[];toast('Saved ✓')}
    catch(e){if(e.message!='login'){toast('Not saved: '+e.message,true);setTimeout(load,1800)}}
  },extra===0?0:450);
}
function bind(){
  $('#coins').onclick=e=>{
    const r=e.target.closest('[data-reset]');
    if(r){e.preventDefault();resetIcon(S.coins[+r.dataset.reset]);return}
    const b=e.target.closest('button');if(!b)return;
    const L=S.coins;
    if(b.dataset.pic!==undefined){pickIcon(L[+b.dataset.pic]);return}
    if(b.dataset.star!==undefined){const sym=L[+b.dataset.star].entry.split(':')[0];S.featured=S.featured||[];
      S.featured=S.featured.includes(sym)?S.featured.filter(x=>x!=sym):[...S.featured,sym];
      b.classList.toggle('on');focusHint();save(0);return}
    if(b.dataset.del!==undefined){if(L.length<2)return toast('Keep at least one coin',true);L.splice(+b.dataset.del,1)}
    else if(b.dataset.up!==undefined){const i=+b.dataset.up;[L[i-1],L[i]]=[L[i],L[i-1]]}
    else if(b.dataset.down!==undefined){const i=+b.dataset.down;[L[i+1],L[i]]=[L[i],L[i+1]]}
    $('#coins').innerHTML=L.map((c,i)=>coinRow(c,i,L.length)).join('');save(0);
  };
  $('#q').oninput=e=>{clearTimeout(searchTimer);const q=e.target.value.trim();
    if(q.length<2){$('#results').innerHTML='';return}
    searchTimer=setTimeout(()=>search(q),350)};
  document.querySelectorAll('[data-seg]').forEach(s=>s.onclick=e=>{const b=e.target.closest('button');if(!b)return;
    S[s.dataset.seg]=b.dataset.v;s.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x==b));save();
    if(['list_view','indices_style','tv_mode'].includes(s.dataset.seg))render()});
  document.querySelectorAll('[data-screen]').forEach(cb=>cb.onchange=()=>{
    const on=new Set(S.screens);cb.checked?on.add(cb.dataset.screen):on.delete(cb.dataset.screen);
    saveScreens(screenOrder(),on)});
  document.querySelectorAll('[data-sup],[data-sdown]').forEach(b=>b.onclick=()=>{
    const o=screenOrder(),k=b.dataset.sup||b.dataset.sdown,i=o.indexOf(k),j=b.dataset.sup?i-1:i+1;
    [o[i],o[j]]=[o[j],o[i]];S.screen_order=o;saveScreens(o,new Set(S.screens))});
  document.querySelectorAll('[data-tvpage]').forEach(cb=>cb.onchange=()=>{
    const on=new Set(S.tv_pages||[]);cb.checked?on.add(cb.dataset.tvpage):on.delete(cb.dataset.tvpage);saveTvPages(tvOrder(),on)});
  document.querySelectorAll('[data-tup],[data-tdown]').forEach(b=>b.onclick=()=>{
    const o=tvOrder(),k=b.dataset.tup||b.dataset.tdown,i=o.indexOf(k),j=b.dataset.tup?i-1:i+1;
    [o[i],o[j]]=[o[j],o[i]];S.tv_order=o;saveTvPages(o,new Set(S.tv_pages||[]))});
  if($('#tvsecs'))$('#tvsecs').onchange=e=>{S.tv_seconds=+e.target.value;save()};
  if($('#mapr'))$('#mapr').onchange=e=>{S.tv_map_radius=+e.target.value;save();render()};
  document.querySelectorAll('[data-pan]').forEach(b=>b.onclick=()=>{const st=(S.tv_map_radius||20)/4,[e,n]=S.tv_map_pan||[0,0];
    const d={n:[0,st],s:[0,-st],e:[st,0],w:[-st,0]}[b.dataset.pan],cl=v=>Math.max(-100,Math.min(100,Math.round(v*10)/10));
    S.tv_map_pan=[cl(e+d[0]),cl(n+d[1])];save();render()});
  if($('#maphf'))$('#maphf').onclick=async()=>{const q=$('#maph').value.trim();if(q.length<3)return;
    const m=q.match(/^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$/);
    if(m){S.tv_map_home=`${(+m[1]).toFixed(5)},${(+m[2]).toFixed(5)}`;S.tv_map_pan=[0,0];save();render();return}
    $('#maphres').innerHTML='<div class="row"><div class="grow name">Looking up…</div></div>';
    try{const {places}=await api('/api/geocode?kind=address&q='+encodeURIComponent(q));
      $('#maphres').innerHTML=places.length?places.map((p,i)=>`<div class="row"><button class="btn" data-home="${i}" style="width:100%;text-align:left;height:auto;padding:10px 12px;white-space:normal">${esc(p.label)}</button></div>`).join(''):'<div class="row"><div class="grow name">No match. Try adding the city, or paste lat, lon from Google Maps.</div></div>';
      document.querySelectorAll('[data-home]').forEach(b=>b.onclick=()=>{const p=places[+b.dataset.home];S.tv_map_home=`${p.lat.toFixed(5)},${p.lon.toFixed(5)}`;S.tv_map_pan=[0,0];save();render()})}
    catch(e){$('#maphres').innerHTML='<div class="row"><div class="grow name">Lookup failed. Check the Pi\'s internet, or paste lat, lon.</div></div>'}};
  if($('#maphr'))$('#maphr').onclick=e=>{e.preventDefault();S.tv_map_home='';save();render()};
  if($('#mapc'))$('#mapc').onclick=()=>{S.tv_map_pan=[0,0];save();render()};
  if($('#tvpower'))$('#tvpower').onchange=e=>{S.tv_power=e.target.checked?'on':'off';render();save()};
  if($('#tvsched'))$('#tvsched').onchange=e=>{S.tv_off_hours=e.target.checked?'23-7':'';render();save()};
  if($('#tvofrom')){const f=()=>{if($('#tvofrom').value==$('#tvoto').value)return toast('Pick two different hours');
    S.tv_off_hours=$('#tvofrom').value+'-'+$('#tvoto').value;save()};$('#tvofrom').onchange=f;$('#tvoto').onchange=f}
  if($('#tvpop'))$('#tvpop').onchange=e=>{S.tv_flight_popup=e.target.checked?'on':'off';save()};
  if($('#feeds'))$('#feeds').onchange=e=>{S.news_feeds=e.target.value.split(/\s+/).filter(Boolean);save()};
  if($('#gfeeds'))$('#gfeeds').onchange=e=>{S.news_general_feeds=e.target.value.split(/\s+/).filter(Boolean);save()};
  if($('#ncrypto'))$('#ncrypto').onchange=e=>{S.news_crypto=e.target.checked?'on':'off';save();render()};
  if($('#ngeneral'))$('#ngeneral').onchange=e=>{S.news_general=e.target.checked?'on':'off';save();render()};
  if($('#npolitics'))$('#npolitics').onchange=e=>{S.news_politics=e.target.checked?'on':'off';save();render()};
  if($('#pfeeds'))$('#pfeeds').onchange=e=>{S.news_politics_feeds=e.target.value.split(/\s+/).filter(Boolean);save()};
  if($('#nper'))$('#nper').onchange=e=>{S.news_per_cycle=+e.target.value;save()};
  if($('#ytch'))$('#ytch').onchange=e=>{S.videos_channels=e.target.value.split(/\s+/).filter(Boolean);save(0);setTimeout(load,1500);setTimeout(load,7000)};
  if($('#vper'))$('#vper').onchange=e=>{S.videos_per_cycle=+e.target.value;save()};
  if($('#vage'))$('#vage').onchange=e=>{S.videos_max_age_days=+e.target.value;save()};
  if($('#vshorts'))$('#vshorts').onchange=e=>{S.videos_skip_shorts=e.target.checked?'on':'off';save()};
  document.querySelectorAll('[data-lg]').forEach(cb=>cb.onchange=()=>{lg(cb.dataset.lg).on=cb.checked;save();render()});
  document.querySelectorAll('[data-lgtop]').forEach(sel=>sel.onchange=()=>{lg(sel.dataset.lgtop).top=+sel.value;save()});
  document.querySelectorAll('[data-unfav]').forEach(b=>b.onclick=()=>{const [k,id]=b.dataset.unfav.split('/');
    const l=lg(k);l.favorites=l.favorites.filter(f=>f.id!=id);save();render()});
  document.querySelectorAll('[data-teamq]').forEach(inp=>inp.oninput=()=>{clearTimeout(inp._t);
    const q=inp.value.trim(),box=$('#teams-'+inp.dataset.teamq);if(q.length<2){box.innerHTML='';return}
    inp._t=setTimeout(()=>teamSearch(inp.dataset.teamq,q,box),350)});
  if($('#isrc'))$('#isrc').onchange=e=>{S.indices_source=e.target.value;save();render()};
  if($('#omk'))$('#omk').onchange=e=>{S.odds_markets=e.target.value.split(/[\s,]+/).filter(Boolean);save(0);setTimeout(load,1500);setTimeout(load,8000)};
  if($('#oper'))$('#oper').onchange=e=>{S.odds_per_cycle=+e.target.value;save()};
  if($('#sodds'))$('#sodds').onchange=e=>{S.sports_odds=e.target.checked?'on':'off';save()};
  if($('#wlist'))$('#wlist').onchange=e=>{S.watchlist=e.target.value.split(/[\s,]+/).filter(Boolean);save(0);setTimeout(load,1500);setTimeout(load,8000)};
  if($('#wpack'))$('#wpack').onchange=e=>{const p=(S.watchlist_packs||[])[+e.target.value];if(!p)return;
    const have=new Set((S.watchlist||[]).map(x=>x.split(':')[0].toUpperCase()));
    const add=p.entries.filter(x=>!have.has(x.split(':')[0]));
    const room=20-(S.watchlist||[]).length;
    if(add.length>room)toast(`Only ${Math.max(0,room)} more fit (20 at most)`,true);
    S.watchlist=[...(S.watchlist||[]),...add.slice(0,Math.max(0,room))];render();save(0);setTimeout(load,1500);setTimeout(load,8000)};
  if($('#wper'))$('#wper').onchange=e=>{S.watchlist_per_cycle=+e.target.value;save()};
  if($('#wref'))$('#wref').onchange=e=>{S.watchlist_refresh=+e.target.value;save()};
  if($('#arcn'))$('#arcn').onchange=e=>{S.arcade_per_cycle=+e.target.value;save()};
  if($('#fradius'))$('#fradius').onchange=e=>{S.flights_radius=+e.target.value;save()};
  if($('#fover'))$('#fover').onchange=e=>{S.flights_overhead=e.target.checked?'on':'off';save();render()};
  document.querySelectorAll('[data-fstar]').forEach(b=>b.onclick=()=>{const f=b.dataset.fstar,s=new Set(S.flights_star||[]);
    s.has(f)?s.delete(f):s.add(f);S.flights_star=[...s];save();render()});
  if($('#ftrack'))$('#ftrack').onchange=e=>{S.flights_track=e.target.value.split(/[\n,;]+/).map(x=>x.trim()).filter(Boolean);save(0);setTimeout(load,2500);setTimeout(load,10000)};
  document.querySelectorAll('[data-air]').forEach(el=>el.onclick=()=>pickAirline(el.dataset.air));
  if($('#airadd'))$('#airadd').onclick=()=>{const c=$('#aircode').value.trim().toUpperCase();
    if(!/^[A-Z0-9]{2,3}$/.test(c))return toast('Enter a 2-letter (AA) or 3-letter (AAL) airline code',true);pickAirline(c)};
  document.querySelectorAll('[data-airreset]').forEach(el=>el.onclick=async ev=>{ev.stopPropagation();
    try{await api('/api/airline-icon/reset?code='+encodeURIComponent(el.dataset.airreset),{});toast('Back to the code tile');load()}
    catch(e){if(e.message!='login')toast(e.message,true)}});
  if($('#fper'))$('#fper').onchange=e=>{S.flights_per_cycle=+e.target.value;save()};
  if($('#iview'))$('#iview').onchange=e=>{S.indices_view=e.target.checked?'both':'percent';save()};
  const findPlace=async()=>{
    const q=$('#zip').value.trim();if(q.length<3)return toast('Enter a ZIP code or city',true);
    const box=$('#places');box.innerHTML='<div class="row"><div class="grow name">Looking up…</div></div>';
    try{
      const {places}=await api('/api/geocode?q='+encodeURIComponent(q));
      if(!places.length){box.innerHTML='<div class="row"><div class="grow name">No match. Try a city name.</div></div>';return}
      box.innerHTML=places.map((p,i)=>`<div class="row" data-p="${i}"><div class="grow">${esc(p.label)}<div class="name">${p.timezone?esc(p.timezone):''}</div></div><div class="add">＋</div></div>`).join('');
      box.onclick=e=>{const r=e.target.closest('[data-p]');if(!r)return;const p=places[+r.dataset.p];
        S.weather_lat=p.lat;S.weather_lon=p.lon;S.weather_place=p.label;if(p.timezone)S.timezone=p.timezone;
        $('#wplace').textContent=p.label;box.innerHTML='';$('#zip').value='';toast('Weather: '+p.label);save(0)};
    }catch(e){if(e.message!='login')box.innerHTML=`<div class="row"><div class="grow err">${esc(e.message)}</div></div>`}
  };
  $('#zipgo').onclick=findPlace;$('#zip').onkeydown=e=>{if(e.key=='Enter')findPlace()};
  const addCity=async()=>{
    const q=$('#xzip').value.trim();if(q.length<3)return toast('Enter a ZIP code or city',true);
    const box=$('#xplaces');box.innerHTML='<div class="row"><div class="grow name">Looking up…</div></div>';
    try{
      const {places}=await api('/api/geocode?q='+encodeURIComponent(q));
      if(!places.length){box.innerHTML='<div class="row"><div class="grow name">No match. Try a city name.</div></div>';return}
      box.innerHTML=places.map((p,i)=>`<div class="row" data-p="${i}"><div class="grow">${esc(p.label)}</div><div class="add">＋</div></div>`).join('');
      box.onclick=e=>{const r=e.target.closest('[data-p]');if(!r)return;const p=places[+r.dataset.p];
        S.weather_extra=[...(S.weather_extra||[]),`${p.label.replace(/[|;]/g,' ')}|${p.lat}|${p.lon}`].slice(0,4);
        toast('Added '+p.label);save(0);render()};
    }catch(e){if(e.message!='login')box.innerHTML=`<div class="row"><div class="grow err">${esc(e.message)}</div></div>`}
  };
  if($('#xzipgo')){$('#xzipgo').onclick=addCity;$('#xzip').onkeydown=e=>{if(e.key=='Enter')addCity()}}
  document.querySelectorAll('[data-xdel]').forEach(b=>b.onclick=()=>{
    S.weather_extra=(S.weather_extra||[]).filter((_,i)=>i!=+b.dataset.xdel);save(0);render()});
  if($('#bright'))$('#bright').oninput=e=>{S.brightness=+e.target.value;$('#bv').textContent=S.brightness+'%';save()};
  if($('#sleep'))$('#sleep').oninput=e=>{S.sleep=+e.target.value;$('#sv').textContent=S.sleep+'s';save()};
  if($('#listview'))$('#listview').onchange=e=>{S.list_view=e.target.checked?'4':'off';save();render()};
  $('#focus').onchange=e=>{S.focus=e.target.checked?'on':'off';focusHint();save()};
  if($('#lpage'))$('#lpage').oninput=e=>{S.list_page_seconds=+e.target.value;$('#lpv').textContent=S.list_page_seconds+'s';save()};
  focusHint();
  if($('#pf'))$('#pf').onchange=e=>{S.portfolio=e.target.checked?'on':'off';save()};
  if($('#pfpriv'))$('#pfpriv').onchange=e=>{S.portfolio_private=e.target.checked?'on':'off';save();render()};
  document.querySelectorAll('[data-hq],[data-hc]').forEach(i=>i.onchange=()=>{
    const h={};holdingsString().split(',').filter(Boolean).forEach(e=>{const b=e.split(':');h[b[0]]=[+b[1],b[2]?+b[2]:null]});
    S.portfolio_holdings=h;save()});
  if($('#dim'))$('#dim').onchange=e=>{S.dim_hours=e.target.checked?'22-7':'';render();save()};
  if($('#dfrom')){const f=()=>{S.dim_hours=$('#dfrom').value+'-'+$('#dto').value;save()};$('#dfrom').onchange=f;$('#dto').onchange=f;
    $('#dbright').oninput=e=>{S.dim_brightness=+e.target.value;$('#dbv').textContent=S.dim_brightness+'%';save()}}
  $('#cur').onchange=e=>{S.currency=e.target.value;save()};
  $('#rr').onchange=e=>{S.refresh_rate=e.target.value;save();setTimeout(load,1200)};
}
function usageRow(){
  const u=S.usage;if(!u)return '';
  const pct=Math.min(100,Math.round(u.calls/u.budget*100));
  const every=u.interval<90?'every minute':`every ${(u.interval/60).toFixed(u.interval%60?1:0)} min`;
  const perMonth=Math.round(30*24*3600/u.interval);
  const note=S.refresh_rate=='auto'
    ? `Auto: refreshing ${every}. Speeds up or slows down to stay under the free limit.`
    : (perMonth>u.budget?`<span class="err">If left on 24/7 this rate would use ~${perMonth.toLocaleString()} calls a month.</span> Fine if the ticker is off part of the day; Auto handles this for you.`:`Refreshing ${every}.`);
  return `<div class="row" style="display:block"><div style="display:flex;justify-content:space-between"><span>Calls this month</span>
    <span class="val">${u.calls.toLocaleString()} / ${u.budget.toLocaleString()}</span></div>
    <div style="height:6px;background:#0f1216;border-radius:3px;margin:8px 0 6px"><div style="height:6px;width:${pct}%;border-radius:3px;background:${pct>85?'var(--down)':'var(--up)'}"></div></div>
    <div class="name" style="white-space:normal">${note}</div></div>`;
}
function pickIcon(c){
  const f=$('#file');f.value='';
  f.onchange=async()=>{
    const file=f.files[0];if(!file)return;
    try{
      // shrink on the phone first: small upload, and HEIC photos become PNG
      const bmp=await createImageBitmap(file);const k=Math.min(1,256/Math.max(bmp.width,bmp.height));
      const cv=document.createElement('canvas');cv.width=Math.round(bmp.width*k);cv.height=Math.round(bmp.height*k);
      cv.getContext('2d').drawImage(bmp,0,0,cv.width,cv.height);
      const blob=await new Promise(r=>cv.toBlob(r,'image/png'));
      const sym=c.entry.split(':')[0];
      const r=await fetch('/api/icon?sym='+encodeURIComponent(sym),{method:'POST',headers:{'Content-Type':'image/png'},body:blob});
      if(r.status==401)return showLogin();
      if(!r.ok)throw new Error((await r.json()).error);
      toast('New picture for '+c.symbol);load();
    }catch(e){toast(e.message||'Upload failed',true)}
  };
  f.click();
}
async function resetIcon(c){
  const sym=c.entry.split(':')[0];
  try{await api('/api/icon/reset?sym='+encodeURIComponent(sym),{});toast(c.symbol+' back to default');load()}
  catch(e){if(e.message!='login')toast(e.message,true)}
}
async function search(q){
  const box=$('#results');box.innerHTML='<div class="row"><div class="grow name">Searching…</div></div>';
  try{
    const {coins}=await api('/api/search?q='+encodeURIComponent(q));
    if(!coins.length){box.innerHTML='<div class="row"><div class="grow name">No matches</div></div>';return}
    box.innerHTML=coins.map((c,i)=>`<div class="row" data-i="${i}">${c.thumb?`<img src="${esc(c.thumb)}" alt="">`:'<div class="ph"></div>'}
      <div class="grow"><div class="sym">${esc(c.symbol)}</div><div class="name">${esc(c.name)}</div></div>
      <div class="rank">${c.market_cap_rank?'#'+c.market_cap_rank:''}</div><div class="add">＋</div></div>`).join('');
    box.onclick=e=>{const r=e.target.closest('[data-i]');if(!r)return;const c=coins[+r.dataset.i];
      const sym=c.symbol.toLowerCase().replace(/[^a-z0-9.\-]/g,'').slice(0,20)||'coin';
      const entry=sym+':'+c.id;
      if(S.coins.some(x=>x.entry==entry||x.entry.split(':')[1]==c.id))return toast('Already on the list');
      S.coins.push({entry,symbol:sym.toUpperCase(),name:c.name,image:c.thumb});pendingMeta.push(c);
      $('#coins').innerHTML=S.coins.map((x,i)=>coinRow(x,i,S.coins.length)).join('');
      box.innerHTML='';$('#q').value='';toast('Added '+c.symbol);save(0)};
  }catch(e){if(e.message!='login')box.innerHTML=`<div class="row"><div class="grow err">${esc(e.message)}</div></div>`}
}
api('/api/state').then(s=>s.authed?load():showLogin());
</script></body></html>
"""

"""scope's web server: the page, its map files and the /api/live endpoints for one site.

    python3 server.py ../livescope [--host 127.0.0.1] [--port 8799]

A site is its own repo (a directory with site.py) that gives its name, links and data providers;
everything else is shared (scope/, web/scope.html). Site code can import its own modules and scope's.
"""
import argparse
import gc
import gzip
import hashlib
import html
import importlib.util
import json
import os
import socket
import sys
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from scope import core

HERE = os.path.dirname(os.path.abspath(__file__))
SITE, P, STATIC = {}, {}, {}          # the site's settings, its providers, path -> (body, gzipped, type, etag, cache)
GEO = {}                              # map file name -> its versioned path (/live/lines.<hash>.bin), given to the page
FOREVER = "public, max-age=31536000, immutable"   # a versioned file never changes: a deploy that changes it changes its name
AIRPORTS = PROCS = GROUND = DIAGRAMS = None
# the page polls traffic every 2 s; everyone looking at the same area gets the same answer object from the site's
# cache, so its JSON and gzip are made once and sent to all of them. Answers live this long at Cloudflare's edge
# (s-maxage), and the page asks for areas on a fixed grid, so most polls are answered there and never reach us.
EDGE_S = {"traffic": 2, "world": 5}
ENCODED, ENCODED_LOCK = OrderedDict(), threading.Lock()   # id(answer) -> (answer, json bytes, gzipped)


def encoded(obj):
    """(json bytes, gzipped) for an answer, made once per answer object (the object is kept, so its id isn't reused)"""
    with ENCODED_LOCK:
        hit = ENCODED.get(id(obj))
        if hit and hit[0] is obj:
            return hit[1], hit[2]
    body = json.dumps(obj, separators=(",", ":")).encode()
    gz = gzip.compress(body, 5)
    with ENCODED_LOCK:
        ENCODED[id(obj)] = (obj, body, gz)
        while len(ENCODED) > 64:
            ENCODED.popitem(last=False)
    return body, gz


ETAGS, ETAG_LOCK = OrderedDict(), threading.Lock()        # id(body) -> (body, etag), as encoded() keeps its answers


def etag_of(body):
    """a quoted ETag for a response body, hashed once per body object (a provider that keeps its body hands back the same one)"""
    with ETAG_LOCK:
        hit = ETAGS.get(id(body))
        if hit and hit[0] is body:
            return hit[1]
    tag = '"%s"' % hashlib.sha1(body).hexdigest()[:16]
    with ETAG_LOCK:
        ETAGS[id(body)] = (body, tag)
        while len(ETAGS) > 64:
            ETAGS.popitem(last=False)
    return tag


# ---------------------------------------------------------------- stall diagnostics
# The site sometimes stops answering for 5-15 s, even the page itself. These log a line (to the journal) only when
# something is off, so the next stall can be matched to what the process was doing: the heartbeat waking late (the
# whole process stalled: GIL, swapping, CPU starved), a slow garbage collection, a slow request, or many connections.
SLOW_REQ_S, LATE_S, SLOW_GC_S, MANY_THREADS = 2.0, 1.0, 0.2, 200
DIAG = {"on": False, "gc": {}, "many": False}


def diag(msg):
    print(f"{SITE.get('name', 'scope')}: {msg}", flush=True)


def rss_mb():
    """the process's memory now (Linux), else its peak"""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // (1 << 20) if sys.platform == "darwin" else peak // 1024     # bytes on macOS, KB on Linux


def on_gc(phase, info):
    gen = info.get("generation")
    if phase == "start":
        DIAG["gc"][gen] = time.perf_counter()
    elif gen in DIAG["gc"]:
        dt = time.perf_counter() - DIAG["gc"].pop(gen)
        if dt > SLOW_GC_S:
            diag(f"slow gc: generation {gen} took {dt * 1000:.0f} ms, {info.get('collected')} collected, rss {rss_mb()} MB")


def heartbeat():
    tick, last = 0.25, time.monotonic()
    while True:
        time.sleep(tick)
        now = time.monotonic()
        if now - last - tick > LATE_S:
            diag(f"stall: heartbeat woke {now - last - tick:.1f} s late, rss {rss_mb()} MB, gc counts {gc.get_count()}, "
                 f"{threading.active_count()} threads")
        last = now


def diagnostics():
    """start the stall diagnostics (once; main() does, a server that serves a site in its own process may too)"""
    if DIAG["on"]:
        return
    DIAG["on"] = True
    gc.callbacks.append(on_gc)
    threading.Thread(target=heartbeat, name="scope-heartbeat", daemon=True).start()


# ---------------------------------------------------------------- watchdog
# The site has hung for hours with the process still running (it took every connection but answered none) until the
# next deploy restarted it. The server asks itself for /api/live/ping, through the same accept queue and handler threads
# as everyone else, and when that fails several times in a row it exits: systemd (Restart=on-failure) starts it again.
PING_EVERY_S, PING_TIMEOUT_S, PING_FAILS = 30, 10, 3


def ping(host, port):
    try:
        with socket.create_connection((host, port), timeout=PING_TIMEOUT_S) as c:
            c.settimeout(PING_TIMEOUT_S)
            c.sendall(b"GET /api/live/ping HTTP/1.0\r\nHost: localhost\r\n\r\n")
            return c.recv(64).startswith(b"HTTP/1.0 200")
    except OSError:
        return False


def watchdog(host, port):
    host = "127.0.0.1" if host in ("", "0.0.0.0") else "::1" if host == "::" else host
    fails = 0
    while True:
        time.sleep(PING_EVERY_S)
        t0 = time.monotonic()
        if ping(host, port):
            fails = 0
            continue
        fails += 1
        diag(f"watchdog: no answer to its own ping ({fails} of {PING_FAILS}, {time.monotonic() - t0:.1f} s), "
             f"rss {rss_mb()} MB, {threading.active_count()} threads")
        if fails >= PING_FAILS:
            diag("watchdog: not answering, exiting so systemd restarts it")
            os._exit(1)


def load(site_dir):
    site_dir = os.path.abspath(site_dir)
    path = os.path.join(site_dir, "site.py")
    if not os.path.isfile(path):
        raise SystemExit(f"no site.py in {site_dir}")
    sys.path[:0] = [HERE, site_dir]             # scope's package, then the site's own modules
    spec = importlib.util.spec_from_file_location("scope_site", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    init(mod.SITE, mod.providers)


def pack(obj):
    """The page's map files, packed: about half the size of their JSON, gzipped (lines.json 410 -> 150 kB). The JSON with
    each long list of numbers (a flat [lon, lat, ...] line) swapped for {"$": its length}, then those numbers in order as
    whole numbers (x 10^s, the fewest decimals that keep every one exact) less the one two before (lon from lon, lat from
    lat), zigzagged into varints. Layout: header length (4 bytes, little-endian), header JSON {"s": s, "d": ...}, varints.
    The page's geo() undoes it; JSON.parse gives the same numbers back, since n / 10^s rounds to what the JSON said."""
    lists = []
    def find(x):
        if isinstance(x, dict):
            assert not any(k.isdigit() for k in x), "a digit key comes first in JS, out of order"   # the page walks in its order
            for v in x.values():
                find(v)
        elif isinstance(x, list):
            if len(x) >= 4 and all(type(v) in (int, float) for v in x):
                lists.append(x)
            else:
                for v in x:
                    find(v)
    find(obj)
    nums = [v for x in lists for v in x]
    s = next((k for k in range(7) if all(round(v * 10 ** k) / 10 ** k == v for v in nums)), None)
    if s is None:                      # more decimals than are worth packing: the JSON as it is
        lists = []
        s = 0
    keep, out = {id(x) for x in lists}, bytearray()
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if not isinstance(x, list):
            return x
        if id(x) not in keep:
            return [walk(v) for v in x]
        prev = [0, 0]
        for i, v in enumerate(x):
            n = round(v * 10 ** s)
            d = n - prev[i & 1]
            prev[i & 1] = n
            d = d * 2 if d >= 0 else -d * 2 - 1
            while d >= 0x80:
                out.append(d & 0x7F | 0x80)
                d >>= 7
            out.append(d)
        return {"$": len(x)}
    head = json.dumps({"s": s, "d": walk(obj)}, separators=(",", ":")).encode()
    return len(head).to_bytes(4, "little") + head + bytes(out)


def init(site, providers):
    """Set the server up for a site: its SITE dict and providers() (see the README). load() calls this for a
    site directory; another server can call it to serve a site in its own process (atc-at-home's dashboard
    does, for its sim replays) and pass requests on to Handler.get."""
    global AIRPORTS, PROCS, GROUND, DIAGRAMS
    SITE.update(site)
    AIRPORTS = core.Airports()
    P.update(providers(airports=AIRPORTS) if "airports" in providers.__code__.co_varnames else providers())
    PROCS = core.Procs(AIRPORTS)
    GROUND = core.Ground(AIRPORTS)
    DIAGRAMS = core.Diagrams(AIRPORTS)
    feats = ["procs", "ground", "diagram"] + [k for k in ("world", "routes", "atis") if P.get(k)] + list(P.get("features", []))
    files = {}
    # map files, as JSON at their old paths (the iOS app reads major.json) and packed at versioned paths for the page,
    # which the browser and Cloudflare (it caches .bin) keep for good: a returning visitor downloads none of them
    geo = {f: open(os.path.join(HERE, "web", "geo", f + ".json"), "rb").read() for f in ("lines", "ksfo", "centers", "airspace", "airlines")}
    geo["major"] = json.dumps(AIRPORTS.major, separators=(",", ":")).encode()
    for f, body in geo.items():
        files["/live/%s.json" % f] = (body, "application/json")
        packed = pack(json.loads(body))
        GEO[f] = "/live/%s.%s.bin" % (f, hashlib.sha1(packed).hexdigest()[:12])
        files[GEO[f]] = (packed, "application/octet-stream")
    client = {k: v for k, v in SITE.items() if k not in ("old_hosts", "port")} | {"features": feats, "geo": dict(GEO)}
    page = open(os.path.join(HERE, "web", "scope.html"), encoding="utf-8").read()
    page = page.replace("<title>livescope</title>", f"<title>{html.escape(SITE['title'])}</title>", 1)
    page = page.replace("<script>\n", "<script>\nconst SITE = " + json.dumps(client).replace("</", "<\\/") + ";\n", 1).encode()
    files["/"] = files["/live"] = (page, "text/html; charset=utf-8")
    # the scope logo: browser tab, home screen (iOS rounds apple-touch-icon itself; the PNGs are square, full-bleed)
    for f, ctype in (("favicon.ico", "image/x-icon"), ("icon.svg", "image/svg+xml"), ("apple-touch-icon.png", "image/png"),
                     ("icon-192.png", "image/png"), ("icon-512.png", "image/png")):
        files["/" + f] = (open(os.path.join(HERE, "web", "icons", f), "rb").read(), ctype)
    files["/manifest.webmanifest"] = (json.dumps({
        "name": SITE["title"], "short_name": SITE.get("name", SITE["title"]), "start_url": "/", "display": "standalone",
        "background_color": "#1c1c1e", "theme_color": "#1c1c1e",
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                  {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                  {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
    }).encode(), "application/manifest+json")
    versioned = set(GEO.values())
    for path, (body, ctype) in files.items():
        STATIC[path] = (body, gzip.compress(body, 9), ctype, '"%s"' % hashlib.sha1(body).hexdigest()[:16],
                        FOREVER if path in versioned else "no-cache")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", gz=None, cache="no-store", etag=None, tag=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, separators=(",", ":")).encode()
        elif isinstance(body, str):
            body = body.encode()
        zipped = "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048
        if zipped:
            body = gz or gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
        if tag:
            self.send_header("X-Tag", tag)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        t0 = time.monotonic()
        try:
            self.get()
        except (ValueError, KeyError):
            self.send(400, {"error": "bad request"})
        finally:
            dt = time.monotonic() - t0
            if dt > SLOW_REQ_S:            # includes sending it, so a slow client counts too
                diag(f"slow request: {self.path.partition('?')[0][:80]} took {dt:.1f} s, {threading.active_count()} threads")
            n = threading.active_count()   # a thread per connection: many at once means requests are piling up
            if n > MANY_THREADS and not DIAG["many"]:
                DIAG["many"] = True
                diag(f"{n} threads (one per open connection), rss {rss_mb()} MB")
            elif n < MANY_THREADS // 2:
                DIAG["many"] = False

    def get(self):
        path, _, qs = self.path.partition("?")
        if SITE.get("old_hosts") and (self.headers.get("Host") or "").lower().startswith(tuple(SITE["old_hosts"])):
            self.send_response(301)
            self.send_header("Location", SITE["url"] + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/live/ping":           # the watchdog's (and anyone's) check that requests are being answered
            return self.send(200, {"ok": True})
        if path == "/index.html":
            path = "/"
        old = path.startswith("/live/") and path.endswith(".bin") and path not in STATIC and path[6:].split(".")[0]
        if old in GEO:                         # a page from before a deploy asking for the old version: today's, not kept for good
            body, gz, ctype, etag, _ = STATIC[GEO[old]]
            return self.send(200, body, ctype, gz=gz, cache="no-cache", etag=etag)
        if path in STATIC:
            # the browser keeps the page and asks each visit whether it changed (a 304 when not: a deploy changes it); the
            # map files it names are versioned, so it keeps those for good and doesn't even ask
            body, gz, ctype, etag, cache = STATIC[path]
            if etag in (self.headers.get("If-None-Match") or ""):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache)
                self.end_headers()
                return
            return self.send(200, body, ctype, gz=gz, cache=cache, etag=etag)
        q = parse_qs(qs)
        f = lambda k, d=0.0: float((q.get(k) or [d])[0])       # noqa: E731
        s = lambda k, n=12: (q.get(k) or [""])[0][:n]          # noqa: E731
        kw = {"server": s("srv", 10)} if "servers" in P.get("features", []) else {}   # sites with several servers (infinitescope)
        if path == "/api/live":
            body, gz = encoded(P["traffic"].get(f("lat"), f("lon"), max(5.0, min(P["max_nm"], f("nm", 60))), **kw))
            # tagged: a page that sends back the tag of the answer it has gets only {same} while nothing changed
            tag, cache = etag_of(body).strip('"'), f"public, max-age=0, s-maxage={EDGE_S['traffic']}"
            if s("tag", 16) == tag:
                return self.send(200, {"same": True}, cache=cache, tag=tag)
            return self.send(200, body, gz=gz, cache=cache, tag=tag)
        if path == "/api/live/area":
            return self.send(200, AIRPORTS.area(f("lat"), f("lon"), f("nm", 30)))
        if path == "/api/live/airport":
            return self.send(200, AIRPORTS.one(s("id")))
        if path == "/api/live/search":
            return self.send(200, AIRPORTS.search(s("q", 40)))
        if path == "/api/live/procs":
            return self.send(200, PROCS.area(f("lat"), f("lon"), f("nm", 30), s("id")))
        if path == "/api/live/ground":
            gz, state = GROUND.get(s("id"))
            if gz is None:
                return self.send(200, {"state": state})
            return self.send(200, gzip.decompress(gz), gz=gz, cache="max-age=86400")   # the browser keeps it a day
        if path == "/api/live/charts":
            cyc, charts = DIAGRAMS.charts(s("id"))
            return self.send(200, {"cycle": cyc, "base": DIAGRAMS.BASE, "charts": charts} if cyc else {"state": charts})
        if path == "/api/live/atis" and P.get("atis"):
            return self.send(200, P["atis"].get(s("id"), **kw))
        if path == "/api/live/world" and P.get("world"):
            # the page asks every half minute but the snapshot changes less often: the browser asks whether it changed (a 304, a few
            # bytes, when not) instead of downloading the whole world again
            body, gz = P["world"].get(**kw)
            etag, cache = etag_of(body), f"public, max-age=0, s-maxage={EDGE_S['world']}"
            if etag in (self.headers.get("If-None-Match") or ""):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache)
                self.send_header("Vary", "Accept-Encoding")
                self.end_headers()
                return
            return self.send(200, body, gz=gz, cache=cache, etag=etag)
        if path == "/api/live/routes" and P.get("routes"):
            return self.send(200, P["routes"].get(s("cs", 2000).split(",")[:80]))
        name = path[len("/api/live/"):] if path.startswith("/api/live/") else ""
        if name in P.get("endpoints", {}):                 # a site's own endpoints (infinitescope: servers, atc, flight)
            return self.send(200, P["endpoints"][name](s))
        self.send(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    # connections waiting to be accepted: socketserver's default is 5, and every request is a new connection (HTTP/1.0), so a
    # burst (a page load asks for several files at once, times every visitor) past that is dropped by the kernel and the
    # other end (Cloudflare's tunnel) only tries again 1, 3, 7 s later: a stall that looks like the server hanging, though it
    # never saw the request (macOS refuses them outright: 210 quick connections failed here with 5, not with 128)
    request_queue_size = 128


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("site", help="the site's directory (its repo checkout, with site.py)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    load(args.site)
    diagnostics()
    port = args.port or SITE.get("port", 8799)
    srv = Server((args.host, port), Handler)
    threading.Thread(target=watchdog, args=(args.host, port), name="scope-watchdog", daemon=True).start()
    print(f"{SITE['name']}: http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

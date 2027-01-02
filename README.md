# scope

A watch-only, STARS-style scope of air traffic that zooms out to a globe: the shared server and client
behind several sites. Each site is its own repo that plugs in one traffic source:

| site | traffic | address |
|---|---|---|
| [livescope](https://github.com/kyleboas/livescope) | real world, from public ADS-B feeds | https://livescope.kyleboas.com |
| [infinitescope](https://github.com/kyleboas/infinitescope) | Infinite Flight's live multiplayer servers | https://infinitescope.kyleboas.com |

scope gives every site the page (canvas, no build step), airports and runways, ILS and extended finals worldwide, US procedures (narrowed to the ones in use, read from the ATIS), the FAA's
charts (airport diagrams, SIDs, STARs, approaches, minimums; US), OSM ground maps, a dark street map background (MAP), weather radar, ATIS/METAR, split view, measuring, layers, ARR/DEP and altitude filters. See
[livescope's README](https://github.com/kyleboas/livescope#readme) for the full feature list.

## Run

Check scope out next to a site and point the server at the site's directory:

```
git clone https://github.com/kyleboas/scope
git clone https://github.com/kyleboas/livescope
python3 scope/server.py livescope --port 8799     # Python 3.10+, standard library only
```

Then open http://localhost:8799. `/` and `/live` serve the page; the API is under `/api/live`. Each site
runs as its own process (its own port and hostname); they can all share one scope checkout.

Environment: `SCOPE_GROUND_DIR` moves the ground-map cache (default `livedata/ground/` in this checkout),
for example when the server runs as a user that can't write here. The FAA chart index goes in its `diagrams/`
(or `SCOPE_DIAGRAM_DIR`; default `livedata/diagrams/`).

Behind Cloudflare: traffic (`/api/live`) is sent with `s-maxage=2` and the worldwide picture (`/api/live/world`)
with `s-maxage=5`, and the page asks for traffic on a fixed grid of areas, so everyone watching about the same place
asks the same URL. Cloudflare doesn't cache JSON by default: a Cache Rule for those two paths (eligible for cache,
edge TTL from the origin's Cache-Control) lets it answer most polls itself.

The page's map files (coastlines, borders, centers, airspace, the airport list) are packed by `server.py` from
`web/geo/*.json` at startup and served at versioned paths (`/live/lines.<hash>.bin`) that are cached for a year
(`immutable`): returning visitors download none of them, and Cloudflare caches `.bin` by default. The JSON stays at
`/live/*.json` for anything else that reads it (livescope's iOS app reads `major.json`).

**Play current map** (⋯ menu in the header; on with KSFO picked) opens [playscope](https://playscope.kyleboas.com) in a new
tab with the aircraft on the map within 60 nm of KSFO as they are (live, or a replay at the moment shown), with their routes
where known. Each starts where it was; you pick the frequencies to work there.

## Cloudflare Workers

A site can also run as a Cloudflare Worker, with no server of its own. `tools/build_site.py` writes what
`server.py` would hold: the page, its packed map files and icons (served as Workers static assets, so they never
reach the Worker's code), and the airports, procedures and FAA chart index cut into small files under `_data/`
(airports in 5-degree tiles, procedures one file per airport, charts by the ident's first two letters), which the
Worker reads only as a request needs them. `worker/src/` is the Worker: the same `/api/live` endpoints, with the same
answers, except ground maps: Overpass doesn't answer Cloudflare, so the Worker answers `{state: "browser"}` and the page
asks Overpass itself and keeps the map in the browser for 30 days.

A site's own data comes from a provider in TypeScript, as `providers()` in `site.py` does for the Python server:

```ts
import { scope } from "../../scope/worker/src";
export default scope(env => ({ maxNm: 400, traffic: (c, lat, lon, nm, kw) => ..., world: ..., atis: ..., endpoints: {...} }));
```

`edge` sets how many seconds an answer may be shared from the location's cache (what `s-maxage` asked of
Cloudflare above); leave it out for data that may only be kept in memory (Infinite Flight's). vatscope was the first
(`worker/` and `wrangler.jsonc` there): check scope out beside the site, then

```
python3 scope/tools/build_site.py vatscope vatscope/dist     # add --no-charts to skip the FAA's 16 MB index
cd vatscope && npx wrangler dev                              # Cloudflare's Workers Builds deploys on a push to main
```

## Writing a site

A site is a directory (normally its own repo) with `site.py`. The server puts scope and the site's
directory on `sys.path`, so `site.py` can `import` the site's other modules and anything in `scope`
(`scope.core` geometry, `scope.weather.Atis`). `site.py` holds two things:

- `SITE`, a dict:
  - required: `name` (also the localStorage prefix), `title` and `url`
  - optional: `port`; `old_hosts`, host prefixes to 301-redirect to `url`; `src_links`, feed name → URL
    for the status line; `hex_link`, `[url with {hex}, label with {HEX}]`; `world_link`, `[url, name]`;
    `no_history` (no trails); `hist_s` (seconds of trail the page keeps, default 32); `stale_s` (how long to dead-reckon a report, default 20); `report_jitter` (reports carry the whole list's time, not each position's: work out each one's time from the distance flown, skip repeated positions, and draw all the traffic in the past, moving between reported positions (on the ground along the mapped taxiways where they fit); an aircraft already taxiing when the page opens starts at its latest position and moves at half speed until it's as far back as the rest, instead of dead-reckoning it); `delay_s` (how far in the past with `report_jitter`, default 40); `smooth_trails` (trail dots at even 4 s spacing that follow the aircraft); `idle_min` (stop
    polling while hidden or after that many minutes without input); `poll_ms`, `world_ms` (page refresh,
    defaults 2000 and 30000) (the page opens on the airport picked last, kept in a cookie, else on the whole globe);
    `metar_label`; `audio`, ICAO → `[[label, stream URL], ...]`, live audio buttons in the airport card
    (MP3 streams are fed through Media Source Extensions when the server sends CORS headers, so they start
    in a second or two instead of 10–15 s; anything else plays in a plain `<audio>`); `tl_home` (set the home
    airport picked last even when the page opens on a recording, `?tl=`); `tl_bar: "strip"` (the timelapse
    controls as a strip along the bottom, with no slider: « 10s / 10s » buttons and ← → instead);
    `airports` (a list of ICAOs: only these can be clicked or searched)
- `providers()` (or `providers(airports=None)` to get the shared `core.Airports`), which returns a dict:
  - `traffic` (required): an object whose `get(lat, lon, nm)` returns
    `{ok, t, center:[lat, lon], nm, src, aircraft:[...]}`. Each aircraft is
    `{id, cs, lat, lon, alt, gs, hdg, vs, ts, ground, air, type, reg, sq, emer}`, optionally with `hex`, `nohdg` (the feed gave no
    direction and `hdg` is a filler 0: parked, it's drawn facing as last reported, or along its stand's line), and with
    `ps` (`[letter, colour]`, a position symbol drawn instead of the dot), `l3` (a third data-block line in the air),
    `gt` (the second line of a ground tag) and `st` (a status line in the aircraft card); a recording passes these in
    its rows' last element, `x`.
  - `max_nm` (required): the most the traffic source covers around a point.
  - `world` (optional): `get()` returns `(json_bytes, gzipped)` in OpenSky's compact form (see
    livescope's `adsb.py` World).
  - `routes` (optional): `get([callsigns])` returns `{cs: [from, lat, lon, to, lat, lon]}` for the callsigns it knows.
  - `atis` (optional): `get(ident)` returns `{atis:[{type, code, text, time}], metar:{raw, cat} | None}`.
  - `features` (optional): extra page features: `aircraft` (the aircraft card shows everything about the selected
    aircraft from an `aircraft` endpoint: `?hex=` returns `{ok, hex, t, src, ac: the feed's readsb record, db:{desc, ownOp,
    year}, country:[name, ISO], typeinfo:{desc, engines, kind, wake}, photo:{src, link, by}}`; `scope.aircraft.Lookup` gives
    the country and type), `servers` (a server picker; then `traffic`, `world` and
    `atis` get a `server=` keyword, from the page's `srv`), `atc` (also the BOARD panel, from the bottom bar or the airport card: the picked airport's arrivals and departures in the air in
    order of time to go (or since leaving), coloured by the spacing between them, from the live feed and the `world` feed's filed
    origins and destinations, and those taxiing; `inbounds` turns on that panel alone, and sites with `aircraft` (livescope) get it too; without a `board`, its chart is drawn from the aircraft on the map: 15-minute bars from an hour ago to two hours ahead), `flight` and `timelapse` (a header
    button listing a site's recordings and a playback bar for them, served by a `timelapse` endpoint (atc-at-home's sim
    replays): `?a=list` returns `{recs, note}`, `?a=frames&id=&from=&every=` their snapshots; a recording may carry
    `clock: "elapsed"` with `zero` (the bar counts from it instead of showing the time of day), `speeds`, `speed`,
    `back: [url, label, title]` (a bar button in place of LIVE ✕) and `sub` (its line in the list)),
    `radio` (with `timelapse`: a radio log beside a recording, from a `radio` endpoint: `?id=` returns `{ok, head, lines:[{t,
    who, cs, g, k, a, ao, text}], colors:{who: colour}, groups:[[g, label, on]], talk_s, alert_s, atis:{ident: atis list}, procs:{ident: {arr, dep, sid, star, approach}}}` (`procs`, the runways
    and procedures the recording used, by CIFP name, is drawn instead of what its ATIS reads as in use);
    lines play along with the bar, a click jumps there, the aircraft talking get ◀, `a` is an alert label (CA) shown on
    `cs` and `ao` for `alert_s` seconds, `k` is alert / warn / note; see atc-at-home's `dashboard/replays.py`),
    `wx` (a Weather group in Layers, all off by default: SIGMETs, G-AIRMETs, CWAs and PIREPs from a `wx`
    endpoint that returns the whole world, `{ok, t, areas:[{k, id, name, hz, alt, from, to, text, poly:[[[lat, lon], ...]]}],
    pireps:[[lat, lon, FL or -1, kind 0 AIREP / 1 PIREP / 2 urgent, ts, raw, turbulence, icing]]}`, k one of sigmet,
    csigmet, isigmet, airmet, cwa; clicking inside an area or on a report shows its text; served by `scope/hazards.py`: `"wx": Hazards().get`),
    `history` (a Flights list in the aircraft card, each replayed on the scope with the timelapse bar, `?fh=<hex>&t=<start>`,
    from a `history` endpoint: `?hex=` returns `{ok, every_s, keep_h, flights:[{t0, t1, cs, from, to, top, gnd, live,
    pts:[[t, lat, lon, alt ft, gs, track, k: 0 air / 1 ground / 2 estimated]]}]}`; `?a=around&hex=&t0=&t1=&nm=` returns
    `{ok, every_s, frames:[[t, OpenSky compact rows, estimate rows]]}`, the other aircraft within nm of it, for the replay's
    TRAFFIC; the replay also charts altitude and ground speed (PROFILE); see livescope's `history.py`),
    `board` (a BOARD header button: the busiest airports over the next 12 h (`?a=top`) and the picked one (`?a=list&ids=`),
    each in short, as a leaderboard sortable by any number, in the side panel in the airport card's place; one opens
    its BOARD panel (above), which then also shows its flights scheduled in the next 3 h and a
    chart of its movements hour by hour for the next 12 h (filed, else the usual) and the busiest hour ahead,
    from a `board` endpoint: `?id=` returns `{ok, id, now_h, hours:[{h, dep, arr, src seen / filed / none}],
    typical:[{h, dep, arr}], dep:[{cs, apt, t, st, src, sched}], arr:[...], filed, seen_h}`; the aircraft on the scope add
    their ETA or taxiing; see livescope's `board.py`) and
    `boats` (a Boats layer, off by default, from a `boats` endpoint: `?lat=&lon=&nm=` returns `{ok, t, src, v:[[mmsi, lat,
    lon, sog kt, cog, heading or -1, ts, name, AIS ship type, destination, nav status]]}`; see livescope's `boats.py`).
  - `endpoints` (optional): `{name: fn(s)}` for `/api/live/<name>`, where `s(key, maxlen)` reads the
    query string. infinitescope's: `servers`, `atc` (`{ok, atc:[{icao, type, user, lat, lon, since}]}`) and
    `flight` (`{plan:{ifr, pts:[[name, lat, lon, alt, proc]]}, track:[[lat, lon, alt]]}`).
  - An aircraft may carry `route` (`[from, lat, lon, to, lat, lon]`): it is trusted over `routes`.

Another Python server can run a site in its own process: import `server.py`, call `init(SITE, providers)`
and pass requests to `Handler.get` (atc-at-home's dashboard does this for its sim replays).

A provider left out turns its feature off in the page (no world dots, no ATIS block, no route lookups).
Anything every site can use belongs in scope (`scope/` or `web/scope.html`), not in a site.

## Data

- `python3 -I tools/build_airports.py <downloads>` (see the script) writes `livedata/airports.json` and
  `web/geo/lines.json` from OurAirports and Natural Earth.
- `python3 -I tools/build_procs.py FAACIFP18 livedata/procs.json` rebuilds the procedures. The FAA
  publishes a new CIFP every 28 days; the one included is cycle 2611.
- `python3 -I tools/build_ils.py nav.dat.gz` writes `livedata/ils.json`, the world's ILS and localizers (Robin Peel's
  navaids, GPL, cycle 2013.10; see the script for the download), matched to the runways in `livedata/airports.json`.
  The page draws a 10 nm final along each localizer, and along the runway itself on long runways that have none on file:
  dashes 1 nm long and 1 nm apart, with a tick every 5 nm, so distance to the runway can be read off it.
  Approaches are dashed the same way, in step with the final.
- `web/geo/ksfo.json` holds KSFO's extended finals, from the atcscope project.
- FAA charts aren't stored: `/api/live/charts?id=` lists the airport's charts in the current d-TPP cycle (the cycle's index
  is read from aeronav.faa.gov once a cycle and cached); the card links each PDF on aeronav.faa.gov.

## Layout

```
server.py        HTTP server for one site: the page (with the site's settings), map files, /api/live*
scope/core.py    geometry, airports (OurAirports) and their ILS, procedures (FAA CIFP), ground maps (OSM), FAA charts
scope/weather.py D-ATIS (atis.info) and METARs (aviationweather.gov)
scope/hazards.py SIGMETs, G-AIRMETs, CWAs and PIREPs (aviationweather.gov) for the weather layers
web/scope.html   the shared client (canvas, no build step)
web/geo/         coastlines/borders/states (Natural Earth) and KSFO finals
livedata/        airports (OurAirports), procedures (FAA CIFP); ground/ is written at runtime
tools/           builders for livedata/ and web/geo/; build_site.py builds a site for Cloudflare Workers
worker/src/      the Cloudflare Worker: server.py's /api/live endpoints from build_site.py's files
```

Not for navigation. Licences and data sources: [NOTICE.md](NOTICE.md). The code is MIT ([LICENSE](LICENSE)).

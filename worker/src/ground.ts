// scope/core.py's Ground: an airport's ground map from OpenStreetMap through the Overpass API (ODbL), fetched the first
// time someone looks at the airport and kept: in R2 when the worker has a GROUND bucket (for good, everywhere), else
// in this Cloudflare location's cache (30 days, or until it's let go). A copy older than 30 days is still served
// while a fresh one is fetched behind it. A map we don't have is fetched while the page's request waits for it:
// Overpass often takes 30-60 s when it's busy, and a Worker's background work (waitUntil) is cut off 30 s after the
// response, so a map fetched in the background never arrived. Requests for the same airport share one fetch.
import type { Data } from "./data";

const URL_ = "https://overpass-api.de/api/interpreter";
const KINDS = "taxiway|taxilane|apron|terminal|parking_position|holding_position";
const TTL = 30 * 86400;
const UA = { "User-Agent": "scope/1 (+https://github.com/kyleboas/scope)" };

type Store = { get(id: string): Promise<{ body: string; t: number } | null>; put(id: string, body: string): Promise<void> };

const busy = new Map<string, Promise<string>>(), failed = new Map<string, number>();

function store(env: { GROUND?: R2Bucket }): Store {
  const r2 = env.GROUND;
  if (r2) {
    return {
      async get(id) {
        const o = await r2.get(`ground/${id}.json`);
        return o ? { body: await o.text(), t: o.uploaded.getTime() / 1000 } : null;
      },
      async put(id, body) { await r2.put(`ground/${id}.json`, body); },
    };
  }
  const key = (id: string) => `https://ground.scope.local/${id}`;
  return {
    async get(id) {
      const r = await caches.default.match(key(id));
      return r ? { body: await r.text(), t: Number(r.headers.get("x-fetched")) || 0 } : null;
    },
    async put(id, body) {
      await caches.default.put(key(id), new Response(body, {
        headers: { "content-type": "application/json", "cache-control": `max-age=${2 * TTL}`, "x-fetched": String(Date.now() / 1000) },
      }));
    },
  };
}

/** [json body, null] when it's here (waiting for Overpass if need be), else [null, state]: failed, pending (too many
 * fetches already going; the page asks again) or unknown */
export async function ground(env: { GROUND?: R2Bucket }, ctx: ExecutionContext, data: Data, ident: string): Promise<[string | null, string | null]> {
  const id = ident.trim().toUpperCase(), ap = (await data.index()).byId.get(id);
  if (!ap) return [null, "unknown"];
  const s = store(env), have = await s.get(id);
  if (have && Date.now() / 1000 - have.t < TTL) return [have.body, null];
  const job = fetchOnce(id, async () => {
    const body = JSON.stringify(await build(id, ap[5], ap[6]));
    await s.put(id, body);
    return body;
  });
  if (have) {                                 // old: refresh it behind the copy we have
    if (typeof job !== "string") ctx.waitUntil(job.catch(() => {}));
    return [have.body, null];
  }
  if (typeof job === "string") return [null, job];
  ctx.waitUntil(job.catch(() => {}));         // so a page closed mid-fetch still keeps what comes back (if within 30 s)
  try { return [await job, null]; } catch { return [null, "failed"]; }
}

function fetchOnce(id: string, make: () => Promise<string>): Promise<string> | string {
  if (Date.now() / 1000 - (failed.get(id) || 0) < 600) return "failed";
  let p = busy.get(id);
  if (!p) {
    if (busy.size >= 4) return "pending";
    p = make();
    busy.set(id, p);
    p.catch(() => { failed.set(id, Date.now() / 1000); }).finally(() => busy.delete(id));
  }
  return p;
}

/** Overpass, tried again while it says it's at capacity (502/503/504/429 come back at once then), for up to 100 s */
async function overpass(q: string): Promise<any[]> {
  const until = Date.now() + 100_000;
  for (let wait = 2000; ; wait *= 2) {
    const r = await fetch(URL_, { method: "POST", body: new URLSearchParams({ data: q }), headers: UA,
      signal: AbortSignal.timeout(Math.max(5000, until - Date.now())) });
    if (r.ok) return ((await r.json()) as any).elements || [];
    if (![429, 502, 503, 504].includes(r.status) || Date.now() + wait > until) throw new Error("overpass " + r.status);
    await new Promise(ok => setTimeout(ok, wait));
  }
}

const query = (sel: string, area: string) =>
  `[out:json][timeout:25];${sel}(nwr${area}["aeroway"~"^(${KINDS})$"];);out geom;`;

export async function build(id: string, lat: number, lon: number) {
  let els = await overpass(query(`area["icao"="${id}"]["aeroway"="aerodrome"]->.a;`, "(area.a)"));
  if (!els.length) els = await overpass(query("", `(around:3500,${lat},${lon})`));
  const r5 = (x: number) => Math.round(x * 1e5) / 1e5;
  const pts = (g: any[]) => g.filter(Boolean).map(p => [r5(p.lat), r5(p.lon)]);
  const out: Record<string, unknown[]> = { tw: [], tl: [], ap: [], tm: [], pp: [], hp: [] };
  for (const e of els) {
    const t = e.tags || {}, k = t.aeroway, ref = t.ref || t.name || "";
    if (e.type === "node") {
      if (k === "parking_position") out.pp.push([ref, r5(e.lat), r5(e.lon)]);
      continue;
    }
    const rings = e.type === "way" ? [pts(e.geometry || [])]
      : (e.members || []).filter((m: any) => (m.role === "outer" || m.role === "") && m.type === "way").map((m: any) => pts(m.geometry || []));
    for (const g of rings) {
      if (g.length < 2) continue;
      if (k === "taxiway") out.tw.push([ref, g]);
      else if (k === "taxilane") out.tl.push([ref, g]);
      else if (k === "apron") out.ap.push(g);
      else if (k === "terminal") out.tm.push([t.name || "", g]);
      else if (k === "holding_position") out.hp.push(g);
      else if (k === "parking_position") { const c = g[g.length >> 1]; out.pp.push([ref, c[0], c[1]]); }
    }
  }
  return out;
}

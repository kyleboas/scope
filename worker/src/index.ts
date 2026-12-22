// scope's server for Cloudflare Workers: server.py's /api/live endpoints, for one site. The page and its map files
// are Workers static assets (tools/build_site.py writes them) and never reach this code; it answers the API, from
// the airports and procedures the build wrote under _data/ and from the site's provider (its traffic, world, ATIS,
// and endpoints of its own), which a site's worker passes in:
//
//     import { scope } from "../scope/worker/src";
//     export default scope(env => ({ maxNm: 400, traffic: ..., world: ..., ... }));
import { Data } from "./data";

export { Data, Index, type Ap, type ApFull } from "./data";
export * from "./geo";
export { atis } from "./weather";
export { hazards } from "./hazards";
export { Lookup, type TypeInfo } from "./aircraft";

export interface Env {
  ASSETS: Fetcher;
  [k: string]: unknown;       // the site's own bindings and secrets
}

export interface Ctx {
  env: Env;
  ctx: ExecutionContext;
  data: Data;
}

/** fast (ATIS only): the page takes a first answer without the slow parts, marked `partial`, and asks again for all of it */
type Kw = { server?: string; fast?: boolean };
type Q = (k: string, n?: number) => string;

export interface Provider {
  maxNm: number;
  features?: string[];
  /** seconds an answer may be shared from this location's cache, as server.py's s-maxage let Cloudflare (none: never;
   *  Infinite Flight's data mustn't be kept anywhere but the one memory cache) */
  edge?: { traffic?: number; world?: number };
  traffic(c: Ctx, lat: number, lon: number, nm: number, kw: Kw): Promise<unknown>;
  /** the worldwide picture as JSON text: the same text for the same picture, so its ETag only changes with it */
  world?(c: Ctx, kw: Kw): Promise<string>;
  atis?(c: Ctx, id: string, kw: Kw): Promise<unknown>;
  routes?(c: Ctx, cs: string[]): Promise<unknown>;
  endpoints?: Record<string, (c: Ctx, s: Q) => Promise<unknown>>;
}

class BadRequest extends Error {}

const json = (body: unknown, cache = "no-store", status = 200, extra: Record<string, string> = {}) =>
  new Response(typeof body === "string" ? body : JSON.stringify(body ?? null), {
    status, headers: { "content-type": "application/json", "cache-control": cache, ...extra },
  });

async function etag(body: string): Promise<string> {
  const h = new Uint8Array(await crypto.subtle.digest("SHA-1", new TextEncoder().encode(body)));
  return '"' + [...h.slice(0, 8)].map(b => b.toString(16).padStart(2, "0")).join("") + '"';
}

/** an answer from this location's cache, or made and put there for `s` seconds (none: made every time) */
async function shared(url: URL, s: number | undefined, ctx: ExecutionContext, make: () => Promise<Response>): Promise<Response> {
  if (!s) return make();
  const key = new Request(url.toString());
  const hit = await caches.default.match(key);
  // the cache's own max-age must not reach the browser (Cloudflare's Browser Cache TTL can even make it hours): it would answer
  // the page's next polls with this same answer itself
  if (hit) return new Response(hit.body, { status: hit.status, headers: { ...Object.fromEntries(hit.headers), "cache-control": "no-store" } });
  const r = await make();
  const keep = r.clone();
  keep.headers.set("cache-control", `public, max-age=${s}`);
  ctx.waitUntil(caches.default.put(key, keep));
  return r;
}

export function scope(make: (env: Env) => Provider): ExportedHandler<Env> {
  let P: Provider | undefined, D: Data | undefined;

  async function api(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(req.url), path = url.pathname, q = url.searchParams;
    P ??= make(env);
    D ??= new Data(env.ASSETS);
    const c: Ctx = { env, ctx, data: D };
    const f = (k: string, d = 0) => {
      const v = q.get(k);
      const n = v === null || v === "" ? d : Number(v.trim());
      if (!Number.isFinite(n)) throw new BadRequest();
      return n;
    };
    const s: Q = (k, n = 12) => (q.get(k) || "").slice(0, n);
    const kw: Kw = (P.features || []).includes("servers") ? { server: s("srv", 10) } : {};

    if (path === "/api/live/ping") return json({ ok: true });
    if (path === "/api/live") {
      const lat = f("lat"), lon = f("lon"), nm = Math.max(5, Math.min(P.maxNm, f("nm", 60)));
      // tagged, so a page that sends back the tag of the answer it has gets only {same} for the same one (not an ETag:
      // these answers are no-store, which browsers never revalidate). Shared at the edge without the page's tag
      const key = new URL(url); key.searchParams.delete("tag");
      const r = await shared(key, P.edge?.traffic, ctx, async () => {
        const t = await P!.traffic(c, lat, lon, nm, kw), body = typeof t === "string" ? t : JSON.stringify(t ?? null);
        return json(body, "no-store", 200, { "x-tag": (await etag(body)).slice(1, -1) });
      });
      const tag = r.headers.get("x-tag");
      if (!tag || s("tag", 16) !== tag) return r;
      ctx.waitUntil(r.body?.cancel() ?? Promise.resolve());
      return json({ same: true }, "no-store", 200, { "x-tag": tag });
    }
    if (path === "/api/live/area") return json(await D.area(f("lat"), f("lon"), f("nm", 30)));
    if (path === "/api/live/airport") return json(await D.one(s("id")));
    if (path === "/api/live/search") return json(await D.search(s("q", 40)));
    if (path === "/api/live/procs") return json(await D.procs(f("lat"), f("lon"), f("nm", 30), s("id")));
    // Overpass doesn't answer Cloudflare (521/522), so the page asks it itself and keeps the map (see web/scope.html)
    if (path === "/api/live/ground") return json({ state: "browser" });
    if (path === "/api/live/charts") return json(await D.charts(s("id")));
    if (path === "/api/live/atis" && P.atis) return json(await P.atis(c, s("id"), { ...kw, fast: s("fast", 1) === "1" }));
    if (path === "/api/live/world" && P.world) {
      // the page asks every half minute but the picture changes less often: a 304 when it hasn't
      const r = await shared(url, P.edge?.world, ctx, async () => {
        const body = await P!.world!(c, kw);
        return json(body, "no-cache", 200, { etag: await etag(body) });
      });
      const tag = r.headers.get("etag");
      if (tag && (req.headers.get("if-none-match") || "").includes(tag)) {
        return new Response(null, { status: 304, headers: { etag: tag, "cache-control": "no-cache" } });
      }
      return new Response(r.body, { headers: { ...Object.fromEntries(r.headers), "cache-control": "no-cache" } });
    }
    if (path === "/api/live/routes" && P.routes) return json(await P.routes(c, s("cs", 2000).split(",").slice(0, 80)));
    const name = path.startsWith("/api/live/") ? path.slice("/api/live/".length) : "";
    const ep = P.endpoints && Object.hasOwn(P.endpoints, name) ? P.endpoints[name] : undefined;
    if (ep) return json(await ep(c, s));
    return json({ error: "not found" }, "no-store", 404);
  }

  return {
    async fetch(req, env, ctx) {
      const path = new URL(req.url).pathname;
      if (req.method !== "GET" && req.method !== "HEAD") return json({ error: "method not allowed" }, "no-store", 405);
      if (path.startsWith("/_data/")) return json({ error: "not found" }, "no-store", 404);     // only read through ASSETS
      if (path.startsWith("/api/live")) {
        try {
          return await api(req, env, ctx);
        } catch (e) {
          if (e instanceof BadRequest) return json({ error: "bad request" }, "no-store", 400);
          throw e;
        }
      }
      // a page from before a deploy asking for a map file's old version: today's, not kept for good
      const old = path.match(/^\/live\/([a-z]+)\.[0-9a-f]+\.bin$/);
      if (old) {
        const geo = await (D ??= new Data(env.ASSETS)).file<Record<string, string>>("geo.json");
        if (geo && geo[old[1]]) {
          const r = await env.ASSETS.fetch(new URL(geo[old[1]], req.url));
          return new Response(r.body, { status: r.status, headers: { "content-type": "application/octet-stream", "cache-control": "no-cache" } });
        }
      }
      return env.ASSETS.fetch(req);
    },
  };
}

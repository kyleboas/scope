// scope/weather.py's Atis: the FAA's D-ATIS through atis.info (US airports that have it, when `datis`) and the latest
// METAR from aviationweather.gov. Each answer is kept in this Cloudflare location's cache as weather.py kept it in
// memory: an ATIS 3 minutes (15 when the airport has none), a METAR 5, a failure 1.
const UA = { "User-Agent": "scope/1 (+https://github.com/kyleboas/scope)" };

async function get(url: string, ttl: number, ua: Record<string, string>): Promise<any> {
  try {
    const r = await fetch(url, { headers: ua, cf: { cacheTtlByStatus: { "200-299": ttl, "404": 900, "400-599": 60 }, cacheEverything: true } });
    if (r.status === 404) return [];
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

export async function atis(ident: string, datis = true, ua = UA): Promise<{ atis: unknown[]; metar: unknown }> {
  ident = ident.toUpperCase();
  if (!/^[A-Z0-9]{3,4}$/.test(ident)) return { atis: [], metar: null };
  const [a, m] = await Promise.all([
    datis && "KPT".includes(ident[0]) && ident.length === 4 ? get("https://atis.info/api/" + ident, 180, ua) : Promise.resolve([]),
    get("https://aviationweather.gov/api/data/metar?format=json&ids=" + ident, 300, ua),
  ]);
  const list = Array.isArray(a) ? a.filter(x => x && typeof x === "object" && x.datis)
    .map(x => ({ type: x.type || "", code: x.code || "", text: x.datis || "", time: x.time || "" })) : [];
  const mm = Array.isArray(m) && m[0] && typeof m[0] === "object" ? m[0] : null;
  return { atis: list, metar: mm ? { raw: mm.rawOb || "", cat: mm.fltCat || "", t: mm.obsTime ?? null } : null };
}

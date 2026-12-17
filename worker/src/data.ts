// The airports, procedures and charts tools/build_site.py wrote under _data/, read through the ASSETS binding a
// piece at a time and kept in the isolate: scope/core.py's Airports, Procs and Diagrams, answering the same way.
import { gcNm } from "./geo";

const TILE = 5;                                    // degrees, as tools/build_site.py
const KINDS = "LMSW";

/** [ident, iata, name, city, country, lat, lon, elev, kind] */
export type Ap = [string, string, string, string, string, number, number, number, string];
/** Ap plus its runways and frequencies */
export type ApFull = [...Ap, unknown[], unknown[]];

export class Data {
  private files = new Map<string, Promise<unknown>>();
  private idx?: Promise<Index>;

  constructor(private assets: Fetcher) {}

  /** a _data/ file, parsed (null when there's none), kept for the isolate's life; the tiles and procedures, many
   *  and only a few wanted at a time, are let go oldest first past 400 */
  file<T>(name: string): Promise<T | null> {
    let p = this.files.get(name);
    if (p) {
      this.files.delete(name);                      // most recently used last
    } else {
      p = this.assets.fetch("https://assets.local/_data/" + name).then(r => (r.ok ? r.json() : null));
      p.catch(() => this.files.delete(name));
    }
    this.files.set(name, p);
    while (this.files.size > 400) this.files.delete(this.files.keys().next().value!);
    return p as Promise<T | null>;
  }

  index(): Promise<Index> {
    if (!this.idx) {
      this.idx = this.assets.fetch("https://assets.local/_data/airports.json").then(r => r.json<Ap[]>()).then(all => new Index(all));
      this.idx.catch(() => (this.idx = undefined));
    }
    return this.idx;
  }

  /** Airports.area: the airports within nm (at most 150), large ones first, then nearest; 600 at most */
  async area(lat: number, lon: number, nm: number): Promise<[...Ap, unknown[]][]> {
    nm = Math.min(nm, 150);
    const dlat = nm / 60, dlon = nm / (60 * Math.max(0.05, Math.cos((lat * Math.PI) / 180)));
    const out: [number, number, ApFull][] = [];
    for (const rows of await Promise.all(tilesAround(lat, lon, dlat, dlon).map(t => this.file<ApFull[]>(`tiles/${t}.json`)))) {
      for (const a of rows || []) {
        if (Math.abs(a[5] - lat) > dlat || Math.abs(((a[6] - lon + 540) % 360) - 180) > dlon) continue;
        const d = gcNm(lat, lon, a[5], a[6]);
        if (d <= nm) out.push([KINDS.indexOf(a[8]), d, a]);
      }
    }
    out.sort((x, y) => x[0] - y[0] || x[1] - y[1]);
    return out.slice(0, 600).map(t => t[2].slice(0, 10) as [...Ap, unknown[]]);
  }

  /** Airports.one: an airport's full row, or null */
  async one(ident: string): Promise<ApFull | null> {
    const id = ident.trim().toUpperCase(), a = (await this.index()).byId.get(id);
    if (!a) return null;
    const rows = await this.file<ApFull[]>(`tiles/${tileOf(a[5], a[6])}.json`);
    return (rows || []).find(r => r[0].toUpperCase() === id) || null;
  }

  async search(q: string, n = 15): Promise<Ap[]> {
    return (await this.index()).search(q, n);
  }

  /** Procs.area: the procedures of the airports within nm (nearest 40), plus `want` wherever it is */
  async procs(lat: number, lon: number, nm: number, want = ""): Promise<Record<string, unknown>> {
    nm = Math.min(nm, 120);
    const where = (await this.file<[string, number, number][]>("procs/index.json")) || [];
    const near: [number, string][] = [];
    for (const [i, la, lo] of where) {
      if (Math.abs(la - lat) < nm / 60 + 0.1) {
        const d = gcNm(lat, lon, la, lo);
        if (d <= nm) near.push([d, i]);
      }
    }
    near.sort((x, y) => x[0] - y[0] || (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0));
    const ids = near.slice(0, 40).map(t => t[1]);
    want = want.trim().toUpperCase();
    if (want && !ids.includes(want) && where.some(w => w[0] === want)) ids.push(want);
    const got = await Promise.all(ids.map(i => this.file<unknown>(`procs/${i}.json`)));
    const out: Record<string, unknown> = {};
    ids.forEach((i, k) => got[k] && (out[i] = got[k]));
    return out;
  }

  /** Diagrams.charts: {cycle, base, charts} for this cycle (as of the last build), or {state} */
  async charts(ident: string): Promise<unknown> {
    const id = ident.trim().toUpperCase();
    const cyc = await this.file<{ cycle: string; base: string }>("charts/cycle.json");
    if (!cyc) return { state: "failed" };
    const shard = id.length >= 2 ? await this.file<Record<string, unknown[]>>(`charts/${id.slice(0, 2)}.json`) : null;
    return { cycle: cyc.cycle, base: cyc.base, charts: (shard && shard[id]) || [] };
  }
}

function tileOf(lat: number, lon: number): string {
  return `${Math.floor(lat / TILE)}_${Math.floor(lon / TILE)}`;
}

/** the tiles a box around (lat, lon) touches, across the antimeridian too */
function tilesAround(lat: number, lon: number, dlat: number, dlon: number): string[] {
  const n = 360 / TILE, out: string[] = [];
  const y0 = Math.floor(Math.max(-90, lat - dlat) / TILE), y1 = Math.floor(Math.min(89.999, lat + dlat) / TILE);
  let x0 = Math.floor((lon - dlon) / TILE), x1 = Math.floor((lon + dlon) / TILE);
  if (x1 - x0 + 1 >= n) { x0 = -n / 2; x1 = n / 2 - 1; }
  for (let y = y0; y <= y1; y++) {
    for (let x = x0; x <= x1; x++) out.push(`${y}_${((((x + n / 2) % n) + n) % n) - n / 2}`);
  }
  return out;
}

/** every airport's first nine fields, by ident; and what Airports.search looks in, made at the first search (the
 *  traffic of a newly started worker waits on the ident lookup only) */
export class Index {
  byId = new Map<string, Ap>();
  private s?: { codes: Map<string, number[]>; up: { id: string; text: string }[]; byKind: number[][] };

  constructor(public all: Ap[]) {
    for (const a of all) this.byId.set(a[0].toUpperCase(), a);
  }

  private tables() {
    if (this.s) return this.s;
    const codes = new Map<string, number[]>(), byKind: number[][] = [...KINDS].map(() => []);
    const up = this.all.map(a => ({ id: a[0].toUpperCase(), text: a[2].toUpperCase() + "\x01" + (a[3] || "").toUpperCase() }));
    this.all.forEach((a, i) => {
      for (const c of new Set([up[i].id, (a[1] || "").toUpperCase()])) {
        if (c) (codes.get(c) || codes.set(c, []).get(c)!).push(i);
      }
      byKind[KINDS.indexOf(a[8])]?.push(i);
    });
    return (this.s = { codes, up, byKind });
  }

  /** Airports.search: an exact ident or IATA code, then idents starting with it, then names or cities holding it;
   *  each of those large ones first, in the airports' own order */
  search(q: string, n = 15): Ap[] {
    q = q.trim().toUpperCase().replace(/[\x00\x01]/g, "");
    if (!q) return [];
    const { codes, up, byKind } = this.tables();
    const kind = (i: number) => KINDS.indexOf(this.all[i][8]);
    const out = [...(codes.get(q) || [])].sort((a, b) => kind(a) - kind(b) || a - b).slice(0, n);
    const seen = new Set(out);
    for (const pass of [(i: number) => up[i].id.startsWith(q), (i: number) => up[i].text.includes(q)]) {
      for (const ids of byKind) {
        for (const i of ids) {
          if (out.length >= n) break;
          if (!seen.has(i) && pass(i)) { seen.add(i); out.push(i); }
        }
      }
    }
    return out.map(i => this.all[i]);
  }
}

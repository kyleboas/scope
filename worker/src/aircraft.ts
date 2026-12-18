// scope/aircraft.py's Lookup: what an aircraft's ICAO type code and 24-bit address say about it (the type's name,
// class and wake category, ICAO Doc 8643; the country the address was issued to, ICAO Annex 10), from the
// _data/aircraft.json tools/build_site.py copies from livedata/aircraft.json.
import type { Data } from "./data";

const ENGINES: Record<string, string> = { J: "jet", T: "turboprop", P: "piston", E: "electric", R: "rocket" };
const KINDS: Record<string, string> = { L: "landplane", S: "seaplane", A: "amphibian", H: "helicopter", G: "gyrocopter", T: "tiltrotor" };
const WAKE: Record<string, string> = { L: "light", M: "medium", H: "heavy", J: "super" };

type Table = { ranges: [number, number, string, string][]; types: Record<string, [string, string, string]> };
export type TypeInfo = { desc: string; wake: string; kind?: string; engines?: string };

export class Lookup {
  constructor(private data: Data) {}

  private table(): Promise<Table> {
    return this.data.file<Table>("aircraft.json").then(t => t || { ranges: [], types: {} });
  }

  /** [country, ISO code] the address block belongs to, or null */
  async country(hex: string): Promise<[string, string] | null> {
    if (!/^[0-9a-fA-F]+$/.test(hex)) return null;
    const n = parseInt(hex, 16), r = (await this.table()).ranges;
    let lo = 0, hi = r.length;                     // bisect_right on the starts, less one
    while (lo < hi) { const m = (lo + hi) >> 1; if (r[m][0] <= n) lo = m + 1; else hi = m; }
    const i = lo - 1;
    return i >= 0 && n <= r[i][1] ? [r[i][2], r[i][3]] : null;
  }

  /** {desc, engines ("2 jet"), kind, wake} for an ICAO type designator, or null */
  async type(code: string | null | undefined): Promise<TypeInfo | null> {
    const types = (await this.table()).types, k = (code || "").toUpperCase();
    const t = Object.hasOwn(types, k) ? types[k] : undefined;
    if (!t) return null;
    const [desc, cls, wake] = t;
    const out: TypeInfo = { desc, wake: WAKE[wake] || "" };
    if (cls.length === 3) {
      const n = cls[1] === "C" ? "coupled" : cls[1];
      out.kind = KINDS[cls[0]] || "";
      const eng = cls[2] === "T" && "HGT".includes(cls[0]) ? "turboshaft" : ENGINES[cls[2]] || "";
      out.engines = cls[1] !== "0" ? `${n} ${eng}`.trim() : "";
    }
    return out;
  }
}

// scope/hazards.py for Cloudflare Workers (a site's feature "wx", /api/live/wx): SIGMETs, AIRMETs, CWAs and PIREPs from
// aviationweather.gov's Data API, the same answer: {ok, t, areas: [{k, id, name, hz, alt, from, to, text, poly}], pireps}.
//
// Each product is fetched through this Cloudflare location's cache, kept FRESH_S, so a location asks aviationweather.gov
// at most every 5 minutes whatever its isolates do. An isolate keeps its last answer and makes a new one in the
// background once it's FRESH_S old; only the very first request waits for one. A product that fails leaves its last copy.
import { pyRound } from "./geo";

const UA = { "User-Agent": "scope/1 (+https://github.com/kyleboas/scope)" };
const AWC = "https://aviationweather.gov/api/data/";
const FRESH_S = 300;
const TEXT_MAX = 3000;
const AIRMET_NAMES: Record<string, string> = {
  IFR: "IFR", MT_OBSC: "mountain obscuration", "TURB-HI": "turbulence (high)", "TURB-LO": "turbulence (low)",
  ICE: "icing", SFC_WND: "surface wind", LLWS: "low-level wind shear", M_FZLVL: "multiple freezing levels",
};

type Area = { k: string; id: string; name: string; hz: string; alt: string; from: number | null; to: number | null; text: string; poly: number[][][] };
type Out = { ok: boolean; t: number; areas: Area[]; pireps: unknown[][] };

const isoT = (s: unknown): number | null => {
  if (typeof s !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d/.test(s)) return null;
  const t = Date.parse(s.slice(0, 19) + "Z");
  return Number.isFinite(t) ? t / 1000 : null;
};

/** GeoJSON (Multi)Polygon -> [[[lat, lon], ...], ...] outer rings, rounded */
function rings(geom: any): number[][][] {
  if (!geom) return [];
  const polys: any[] = geom.type === "Polygon" ? [geom.coordinates] : geom.type === "MultiPolygon" ? geom.coordinates || [] : [];
  return polys.filter(p => p && p[0] && p[0].length >= 3).map(p => p[0].map((c: number[]) => [pyRound(c[1], 3), pyRound(c[0], 3)]));
}

/** an altitude in feet -> 'SFC', 'FL180' or '3000' */
function ft(v: unknown): string {
  if (v === null || v === undefined || v === "") return "";
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  const i = Math.trunc(n);
  return i <= 0 ? "SFC" : i >= 18000 ? "FL" + String(Math.floor(i / 100)).padStart(3, "0") : String(i);
}

/** a G-AIRMET level: '130' (hundreds of feet), 'SFC' or 'FZL' */
function hundreds(v: unknown): string {
  const s = String(v ?? "").trim();
  return /^\d+$/.test(s) ? ft(parseInt(s) * 100) : s;
}

function band(lo: unknown, hi: unknown): string {
  const l = ft(lo), h = ft(hi);
  return h ? `${l || "SFC"}–${h}` : l && l !== "SFC" ? `above ${l}` : "";
}

const title = (s: string) => s.toLowerCase().replace(/(^|[^a-z])([a-z])/g, (_, a, b) => a + b.toUpperCase());
const hhmm = (t: number) => { const d = new Date(t * 1000); return String(d.getUTCHours()).padStart(2, "0") + String(d.getUTCMinutes()).padStart(2, "0") + "Z"; };
const props = (x: any) => (x && x.properties) || {};

async function awc(what: string): Promise<any[] | null> {
  try {
    const r = await fetch(AWC + what, {
      headers: UA, signal: AbortSignal.timeout(25000),
      cf: { cacheTtlByStatus: { "200-299": FRESH_S, "300-599": -1 }, cacheEverything: true },
    });
    if (!r.ok) throw new Error("HTTP " + r.status);
    return ((await r.json()) as any).features || [];
  } catch (e) {
    console.log(`hazards: aviationweather.gov ${what.split("?")[0]}: ${e}`);   // one product being down leaves the last copy
    return null;
  }
}

const wx: Record<"sigmet" | "isigmet" | "airmet" | "cwa", Area[]> & { pireps: unknown[][] } = { sigmet: [], isigmet: [], airmet: [], cwa: [], pireps: [] };
let out: Out = { ok: false, t: 0, areas: [], pireps: [] };
let wxT = 0;
let busy: Promise<void> | null = null;

async function load(): Promise<boolean> {
  const [sig, isig, gair, cwa, pirep] = await Promise.all(["airsigmet?format=geojson", "isigmet?format=geojson", "gairmet?format=geojson",
    "cwa?format=geojson", "pirep?format=geojson&age=2&bbox=-90,-180,90,180"].map(awc));
  if (sig) {
    wx.sigmet = sig.filter(x => props(x).airSigmetType === "SIGMET").map(x => {
      const p = props(x);
      return {
        k: p.hazard === "CONVECTIVE" ? "csigmet" : "sigmet", id: `${p.icaoId ?? "None"} ${p.seriesId ?? "None"}`,
        name: `SIGMET ${p.seriesId || ""}`.trim(), hz: p.hazard || "",
        alt: band(p.altitudeLow1 || p.altitudeLow2, p.altitudeHi2 || p.altitudeHi1),
        from: isoT(p.validTimeFrom), to: isoT(p.validTimeTo), text: (p.rawAirSigmet || "").slice(0, TEXT_MAX), poly: rings(x.geometry),
      };
    });
  }
  if (isig) {
    wx.isigmet = isig.map(x => {
      const p = props(x), fir = String(p.firName || ""), sp = fir.indexOf(" ");
      return {
        k: "isigmet", id: `${p.firId ?? "None"} ${p.seriesId ?? "None"}`,
        name: `SIGMET ${p.seriesId || ""} ${title(sp < 0 ? fir : fir.slice(sp + 1))}`.trim(),
        hz: [p.qualifier, p.hazard].filter(Boolean).join(" "), alt: band(p.base, p.top),
        from: isoT(p.validTimeFrom), to: isoT(p.validTimeTo), text: (p.rawSigmet || "").slice(0, TEXT_MAX), poly: rings(x.geometry),
      };
    });
  }
  if (gair) {
    const a: Area[] = [];
    for (const x of gair) {
      const p = props(x), hz = p.hazard || "";
      if (!Object.hasOwn(AIRMET_NAMES, hz)) continue;          // FZLVL: freezing level contours, not areas
      const vt = isoT(p.validTime);
      a.push({
        k: "airmet", id: `${p.product ?? "None"} ${p.tag ?? "None"} ${hz}`, name: `G-AIRMET ${title(p.product || "")} ${p.tag || ""}`.trim(),
        hz, alt: p.top ? `${hundreds(p.base) || "SFC"}–${hundreds(p.top)}` : "",
        from: null, to: vt ? vt + 5400 : null,                   // a snapshot for its time ±90 min
        text: [AIRMET_NAMES[hz] + (p.severity ? " " + p.severity : ""), p.dueTo && "due to " + p.dueTo,
          p.fzlbase && `freezing level ${hundreds(p.fzlbase)}–${hundreds(p.fzltop)}`, vt && "forecast for " + hhmm(vt)].filter(Boolean).join("; "),
        poly: rings(x.geometry),
      });
    }
    wx.airmet = a;
  }
  if (cwa) {
    wx.cwa = cwa.map(x => {
      const p = props(x);
      return {
        k: "cwa", id: `${p.cwsu ?? "None"} ${p.seriesId ?? "None"}`, name: `CWA ${p.cwsu || ""} ${p.seriesId || ""}`.trim(),
        hz: [p.qualifier, p.hazard].filter(Boolean).join(" "), alt: band(p.base, p.top),
        from: isoT(p.validTimeFrom), to: isoT(p.validTimeTo), text: (p.cwaText || "").slice(0, TEXT_MAX), poly: rings(x.geometry),
      };
    });
  }
  if (pirep) {
    const a: unknown[][] = [];
    for (const x of pirep) {
      const p = props(x), g = (x && x.geometry) || {}, c = g.type === "Point" ? g.coordinates : null;
      if (!c || !c.length) continue;
      const kind = p.airepType === "PIREP" ? 1 : p.airepType === "Urgent PIREP" ? 2 : 0;
      a.push([pyRound(c[1], 3), pyRound(c[0], 3), Number.isInteger(p.fltlvl) ? p.fltlvl : -1, kind, isoT(p.obsTime),
        (p.rawOb || "").slice(0, 600), [p.tbFreq1, p.tbInt1, p.tbType1].filter(Boolean).join(" "),
        [p.icgInt1, p.icgType1].filter(Boolean).join(" ")]);
    }
    wx.pireps = a;
  }
  return [sig, isig, gair, cwa, pirep].some(f => f !== null);
}

async function refresh() {
  const t = Date.now() / 1000;
  wxT = (await load()) ? t : t - FRESH_S + 60;                 // all failed: again in a minute
  out = { ok: !!wxT, t: Math.round(Date.now() / 1000), areas: [...wx.sigmet, ...wx.isigmet, ...wx.airmet, ...wx.cwa], pireps: wx.pireps };
}

export async function hazards(ctx: ExecutionContext): Promise<Out> {
  if (!busy && Date.now() / 1000 - wxT > FRESH_S) {
    busy = refresh().finally(() => { busy = null; });
    if (out.ok) ctx.waitUntil(busy);
    else await busy;
  }
  return out;
}

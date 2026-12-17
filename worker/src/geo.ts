// scope/core.py's great-circle helpers
export const R_NM = 3440.065;
const rad = (d: number) => (d * Math.PI) / 180;
const deg = (r: number) => (r * 180) / Math.PI;

export function gcNm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const p1 = rad(lat1), p2 = rad(lat2), dl = rad(lon2 - lon1);
  const h = Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return 2 * R_NM * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function gcBrg(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const p1 = rad(lat1), p2 = rad(lat2), dl = rad(lon2 - lon1);
  return (deg(Math.atan2(Math.sin(dl) * Math.cos(p2), Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl))) + 360) % 360;
}

export function gcDest(lat: number, lon: number, brg: number, nm: number): [number, number] {
  const p1 = rad(lat), l1 = rad(lon), th = rad(brg), dr = nm / R_NM;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(dr) + Math.cos(p1) * Math.sin(dr) * Math.cos(th));
  const l2 = l1 + Math.atan2(Math.sin(th) * Math.sin(dr) * Math.cos(p1), Math.cos(dr) - Math.sin(p1) * Math.sin(p2));
  return [deg(p2), ((deg(l2) + 540) % 360) - 180];
}

/** Python's round(): the exact value rounded, halves to even, so a site's numbers match what server.py sent
 *  (toFixed rounds the exact binary value too, x * 10 ** nd wouldn't: 37.710175 is 37.71017499..., so 37.71017) */
export function pyRound(x: number, nd = 0): number {
  if (nd === 0) {
    const f = Math.floor(x), d = x - f;
    return d > 0.5 || (d === 0.5 && f % 2 !== 0) ? f + 1 : f;
  }
  if (!Number.isFinite(x) || Math.abs(x) >= 1e15) return x;
  const a = Math.abs(x), m = 10 ** nd, v = a * m, f = Math.floor(v);
  if (Math.abs(v - f - 0.5) > 1e-6) return (x < 0 ? -1 : 1) * (v - f > 0.5 ? f + 1 : f) / m;   // not near a half: x * m will do
  const full = a.toFixed(100), dot = full.indexOf(".");
  let r = Number(a.toFixed(nd));                                   // a tie goes up here
  if (/^50*$/.test(full.slice(dot + 1 + nd))) {                    // an exact tie: to the even one
    const down = full.slice(0, dot + 1 + nd);
    if (Number(down[down.length - 1]) % 2 === 0) r = Number(down);
  }
  return x < 0 ? -r : r;
}

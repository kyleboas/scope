"""web/geo/airlines.json: airline radio callsigns (telephony designators), and airline names, to ICAO codes,
{"SPEEDBIRD": "BAW", "BRITISH AIRWAYS": "BAW", ...}, so the inbounds panel can write Infinite Flight's "Speedbird 287" as
BAW287. From OpenFlights' airline database (ODbL 1.0):

    curl -LO https://raw.githubusercontent.com/jpatokal/openflights/master/data/airlines.dat
    python3 -I tools/build_airlines.py airlines.dat web/geo/airlines.json

Only airlines marked active, with a three-letter ICAO code, plus EXTRA (ones the database gets wrong or lacks). A callsign two
of them share goes to the one with an IATA code; one still shared after that is left out. Names come after callsigns and
never replace one.
"""
import csv, json, re, sys

EXTRA = {"FEDEX": "FDX", "UPS": "UPS", "FRONTIER": "FFT", "SPIRIT": "NKS", "QATAR": "QTR", "ALL NIPPON": "ANA",
         "KOREAN AIR": "KAL", "JAPAN AIR": "JAL", "AIR FRANCE": "AFR", "AEROMEXICO": "AMX", "VIRGIN": "VIR", "AVIANCA": "AVA"}

src, out = sys.argv[1], sys.argv[2]
calls, names = {}, {}
norm = lambda s: re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())).strip()
for row in csv.reader(open(src, encoding="utf-8")):
    if len(row) < 8:
        continue
    # an unquoted comma in a name ("Alaska Airlines, Inc.") splits it: the fields are read from the end
    name, iata, icao, call, active = row[1], row[-5], row[-4], row[-3], row[-1]
    if active != "Y" or not re.fullmatch(r"[A-Z]{3}", icao or ""):
        continue
    has_iata = bool(re.fullmatch(r"[A-Z0-9]{2}", iata or ""))
    call = norm(call)
    if len(call) >= 3 and call not in ("N A",):
        calls.setdefault(call, []).append((icao, has_iata))
    n = norm(name)
    for v in {n, re.sub(r" (AIR ?LINES|AIRWAYS|AIRLINE|AVIATION|INTERNATIONAL)$", "", n)}:
        if len(v) >= 3:
            names.setdefault(v, []).append((icao, has_iata))

def pick(rows):
    codes = {c for c, _ in rows}
    if len(codes) > 1:
        codes = {c for c, i in rows if i}
    return codes.pop() if len(codes) == 1 else None

table = {k: c for k, rows in names.items() if (c := pick(rows))}
table.update({k: c for k, rows in calls.items() if (c := pick(rows))})
table.update(EXTRA)
json.dump(dict(sorted(table.items())), open(out, "w"), separators=(",", ":"))
print(len(table), "callsigns and names")

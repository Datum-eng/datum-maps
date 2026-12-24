"""Turns a GTFS timetable zip (RTD publishes one) into transit.bin, which the phone searches by itself."""
import array, csv, io, struct, sys, zipfile

def rows(z, name):
    if name not in z.namelist():
        return []
    return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig"))

def seconds(text):
    h, m, s = text.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)

def build(gtfs, out):
    with zipfile.ZipFile(gtfs) as z:
        stops, stop_ids = [], {}
        for r in rows(z, "stops.txt"):
            if r.get("stop_lat") and r.get("stop_lon"):
                stop_ids[r["stop_id"]] = len(stops)
                stops.append((r.get("stop_name", ""), float(r["stop_lat"]), float(r["stop_lon"])))
        routes = {r["route_id"]: r.get("route_short_name") or r.get("route_long_name") or "" for r in rows(z, "routes.txt")}
        services, service_ids = [], {}
        def service(key):
            if key not in service_ids:
                service_ids[key] = len(services)
                services.append([0, 0, 0, []])   # weekday bits (Mon = 1), first date, last date, exceptions
            return service_ids[key]
        for r in rows(z, "calendar.txt"):
            s = services[service(r["service_id"])]
            days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
            s[0] = sum(1 << i for i, d in enumerate(days) if r[d] == "1")
            s[1], s[2] = int(r["start_date"]), int(r["end_date"])
        for r in rows(z, "calendar_dates.txt"):
            services[service(r["service_id"])][3].append((int(r["date"]), int(r["exception_type"])))
        trips, trip_ids = [], {}
        for r in rows(z, "trips.txt"):
            trip_ids[r["trip_id"]] = len(trips)
            trips.append((routes.get(r["route_id"], ""), r.get("trip_headsign", ""), service(r["service_id"])))
        calls = [[] for _ in trips]
        for r in rows(z, "stop_times.txt"):
            trip, stop = trip_ids.get(r["trip_id"]), stop_ids.get(r["stop_id"])
            if trip is None or stop is None:
                continue
            arrive, depart = r.get("arrival_time"), r.get("departure_time")
            if arrive or depart:   # untimed points are skipped; the neighbours carry the ride
                calls[trip].append((int(r["stop_sequence"]), stop, seconds(arrive or depart), seconds(depart or arrive)))
    hops = []   # (depart, arrive, from, to, trip)
    for trip, stops_called in enumerate(calls):
        stops_called.sort()
        for a, b in zip(stops_called, stops_called[1:]):
            hops.append((a[3], b[2], a[1], b[1], trip))
    hops.sort(key=lambda h: (h[0], h[1]))   # stable, so a trip's own hops stay in order

    def text(f, s):
        raw = s.encode()[:60000]
        f.write(struct.pack(">H", len(raw)) + raw)
    with open(out, "wb") as f:
        f.write(b"HMT1" + struct.pack(">iiii", len(stops), len(services), len(trips), len(hops)))
        for name, lat, lon in stops:
            text(f, name)
            f.write(struct.pack(">ii", round(lat * 1e6), round(lon * 1e6)))
        for mask, first, last, exceptions in services:
            f.write(struct.pack(">iiii", mask, first, last, len(exceptions)))
            for date, kind in exceptions:
                f.write(struct.pack(">ii", date, kind))
        for route, headsign, s in trips:
            text(f, route)
            text(f, headsign)
            f.write(struct.pack(">i", s))
        for column in range(5):
            a = array.array("i", (h[column] for h in hops))
            if sys.byteorder == "little":
                a.byteswap()
            f.write(a.tobytes())
    print(f"Transit: {len(stops):,} stops, {len(trips):,} trips")

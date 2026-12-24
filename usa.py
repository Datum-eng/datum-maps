"""Builds the whole-country overview: a light map of the lower 48, every interstate and freeway for long trips,
and towns to search for. Run by .github/workflows/usa.yml."""
import json, math, os, subprocess, sys, urllib.request, zipfile, time
from types import SimpleNamespace as NS
import osmium
from common import create, add, Roads

DATA = os.environ.get("DATA_DIR", "data")
STATES = ("alabama arizona arkansas california colorado connecticut delaware district-of-columbia florida georgia idaho "
          "illinois indiana iowa kansas kentucky louisiana maine maryland massachusetts michigan minnesota mississippi "
          "missouri montana nebraska nevada new-hampshire new-jersey new-mexico new-york north-carolina north-dakota ohio "
          "oklahoma oregon pennsylvania rhode-island south-carolina south-dakota tennessee texas utah vermont virginia "
          "washington west-virginia wisconsin wyoming").split()
KEEP = ["w/highway=motorway,motorway_link,trunk,trunk_link", "n/place=city,town"]

def fetch(url, to):
    for attempt in range(4):
        try:
            return urllib.request.urlretrieve(url, to)
        except OSError:
            if attempt == 3:
                raise
            time.sleep(30)

class Count(osmium.SimpleHandler):
    """Which points are shared between roads; those must survive simplifying, or junctions come apart."""
    def __init__(self):
        super().__init__()
        self.seen, self.shared = set(), set()
    def way(self, w):
        for n in w.nodes:
            (self.shared if n.ref in self.seen else self.seen).add(n.ref)

def thin(points, keep, metres=30):
    """Drops points that sit within a few metres of a straight line between their neighbours."""
    out = [False] * len(points)
    fixed = [i for i, p in enumerate(points) if i in (0, len(points) - 1) or p.ref in keep]
    for i in fixed:
        out[i] = True
    stack = list(zip(fixed, fixed[1:]))
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        k = math.cos(math.radians(points[a].location.lat))
        ax, ay = points[a].location.lon * 111000 * k, points[a].location.lat * 111000
        dx, dy = points[b].location.lon * 111000 * k - ax, points[b].location.lat * 111000 - ay
        def off(i):
            x, y = points[i].location.lon * 111000 * k - ax, points[i].location.lat * 111000 - ay
            length = dx * dx + dy * dy
            t = max(0, min(1, (x * dx + y * dy) / length)) if length else 0
            return math.hypot(x - t * dx, y - t * dy)
        far = max(range(a + 1, b), key=off)
        if off(far) > metres:
            out[far] = True
            stack += [(a, far), (far, b)]
    return [p for p, kept in zip(points, out) if kept]

class Highways(Roads):
    def __init__(self, shared):
        super().__init__()
        self.shared = shared
    def way(self, w):
        pts = [NS(ref=n.ref, location=NS(lat=n.location.lat, lon=n.location.lon, valid=lambda: True))
               for n in w.nodes if n.location.valid()]
        if len(pts) > 1:
            super().way(NS(tags=w.tags, id=w.id, nodes=thin(pts, self.shared)))

class Towns(osmium.SimpleHandler):
    def __init__(self, state):
        super().__init__()
        self.state, self.found = state, {}
    def node(self, n):
        if n.tags.get("place") in ("city", "town") and "name" in n.tags and n.location.valid():
            self.found[n.id] = (n.tags["name"], n.tags["place"], self.state, n.location.lat, n.location.lon)

def build(parts):
    """parts is a list of (state name, filtered file)."""
    towns = {}
    for state, path in parts:
        t = Towns(state)
        t.apply_file(path)
        towns.update(t.found)
    whole = f"{DATA}/usa.osm.pbf"
    subprocess.run(["osmium", "merge", "--overwrite", "-o", whole] + [p for _, p in parts], check=True)
    count = Count()
    count.apply_file(whole)
    shared, count.seen = count.shared, None
    roads = Highways(shared)
    roads.apply_file(whole, locations=True)
    roads.save(f"{DATA}/roads.bin")
    print(f"Highways: {len(roads.edges):,} segments, {len(roads.lat):,} points")
    if os.path.exists(f"{DATA}/places.db"):
        os.remove(f"{DATA}/places.db")
    db = create(f"{DATA}/places.db")
    for name, kind, state, lat, lon in towns.values():
        add(db, "place", name, kind, state, None, None, None, lat, lon)
    db.commit()
    db.close()
    print(f"Towns: {len(towns):,}")
    with open(f"{DATA}/info.json", "w") as f:
        json.dump({"center": [-97.5, 39.0], "zoom": 3.5}, f)
    with open(f"{DATA}/cameras.json", "w") as f:
        f.write("[]")
    with zipfile.ZipFile(f"{DATA}/usa.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for n in ("info.json", "tiles.pmtiles", "places.db", "roads.bin", "cameras.json"):
            if os.path.exists(f"{DATA}/{n}"):
                z.write(f"{DATA}/{n}", n)

def main():
    os.makedirs(DATA, exist_ok=True)
    parts = []
    for s in STATES:
        print(s, flush=True)
        full, small = f"{DATA}/state.osm.pbf", f"{DATA}/{s}.osm.pbf"
        fetch(f"https://download.geofabrik.de/north-america/us/{s}-latest.osm.pbf", full)
        subprocess.run(["osmium", "tags-filter", "--overwrite", "-o", small, full] + KEEP, check=True)
        os.remove(full)
        parts.append((s.replace("-", " ").title(), small))
    build(parts)

if __name__ == "__main__":
    main()

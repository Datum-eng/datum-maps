"""Builds one region's map pack for Datum. Run by .github/workflows/build.yml."""
import json, math, os, shutil, time, subprocess, urllib.request, zipfile
import osmium
import transit
from common import create, add, norm, roads, cameras

DATA = os.environ.get("DATA_DIR", "/data")
BBOX = os.environ.get("BBOX", "-105.35,39.45,-104.65,40.00")
PBF_URL = os.environ.get("PBF_URL", "https://download.geofabrik.de/north-america/us/colorado-latest.osm.pbf")
W, S, E, N = map(float, BBOX.split(","))

def overture(kind):
    out = f"{DATA}/{kind}.geojsonseq"
    print(f"Downloading {kind}s from Overture...", flush=True)
    subprocess.run(["overturemaps", "download", f"--bbox={BBOX}", "-f", "geojsonseq", f"--type={kind}", "-o", out], check=True)
    with open(out) as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if line:
                yield json.loads(line)
    os.remove(out)

def details(tags):
    out = {}
    for key, *names in (("menu", "website:menu", "menu:url", "contact:menu"), ("image", "image"), ("commons", "wikimedia_commons"),
                        ("cuisine", "cuisine"), ("wheelchair", "wheelchair"), ("outdoor", "outdoor_seating"), ("takeout", "takeaway"),
                        ("drivethrough", "drive_through"), ("vegetarian", "diet:vegetarian"), ("vegan", "diet:vegan"), ("wifi", "internet_access")):
        value = next((tags.get(n) for n in names if tags.get(n)), None)
        if value and value != "no":
            out[key] = value[:300]
    return out

class OSM(osmium.SimpleHandler):
    """Named places with hours, a menu, a photo or other details people added to OpenStreetMap."""
    def __init__(self):
        super().__init__()
        self.found = []
    def take(self, tags, lat, lon):
        if "name" not in tags or not (S <= lat <= N and W <= lon <= E):
            return
        category = tags.get("amenity") or tags.get("shop") or tags.get("leisure") or tags.get("tourism")
        extra = details(tags)
        if category and ("opening_hours" in tags or extra):
            self.found.append({"name": tags["name"], "hours": tags.get("opening_hours"), "extra": extra, "lat": lat, "lon": lon,
                "category": category,
                "phone": tags.get("phone"), "website": tags.get("website"),
                "address": " ".join(filter(None, [tags.get("addr:housenumber"), tags.get("addr:street")])) or None})
    def node(self, n):
        if n.location.valid():
            self.take(n.tags, n.location.lat, n.location.lon)
    def way(self, w):
        pts = [x.location for x in w.nodes if x.location.valid()]
        if pts:
            self.take(w.tags, sum(p.lat for p in pts) / len(pts), sum(p.lon for p in pts) / len(pts))

def extract(src, out):
    """Cut the map area out of the state file (on Windows there is no osmium command to do it)."""
    if shutil.which("osmium"):
        return subprocess.run(["osmium", "extract", "--overwrite", f"--bbox={BBOX}", "-o", out, src], check=True)
    inside = set()
    with osmium.BackReferenceWriter(out, ref_src=src, overwrite=True) as writer:
        ways = set()
        for o in osmium.FileProcessor(src):   # the file lists nodes, then ways, then relations
            if o.is_node():
                if o.location.valid() and W <= o.lon <= E and S <= o.lat <= N:
                    inside.add(o.id)
                    writer.add(o)
            elif o.is_way():
                if any(n.ref in inside for n in o.nodes):
                    ways.add(o.id)
                    writer.add(o)
            elif any(m.type == "w" and m.ref in ways for m in o.members):
                writer.add(o)

def near(a, b, metres=150):
    return math.hypot((a["lat"] - b["lat"]) * 111000, (a["lon"] - b["lon"]) * 85000) <= metres

def same_name(a, b):
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or a.startswith(b + " ") or b.startswith(a + " "))

def build(path, places, addresses, osm):
    db = create(path)
    grid = {}
    for o in osm:
        grid.setdefault((round(o["lat"], 2), round(o["lon"], 2)), []).append(o)
    used = set()
    for f in places:
        p = f["properties"]
        name = (p.get("names") or {}).get("primary")
        if not name or p.get("operating_status") == "permanently_closed" or (p.get("confidence") or 1) < 0.4:
            continue
        lon, lat = f["geometry"]["coordinates"]
        here = {"lat": lat, "lon": lon}
        hit = None
        for dy in (-0.01, 0, 0.01):
            for dx in (-0.01, 0, 0.01):
                for o in grid.get((round(lat + dy, 2), round(lon + dx, 2)), []):
                    if not hit and id(o) not in used and same_name(name, o["name"]) and near(here, o):
                        hit = o
        if hit:
            used.add(id(hit))
        a = (p.get("addresses") or [{}])[0]
        address = ", ".join(filter(None, [a.get("freeform"), a.get("locality"), a.get("region")]))
        category = (p.get("taxonomy") or p.get("categories") or {}).get("primary")
        add(db, "place", name, category, address, (p.get("phones") or [None])[0],
            (p.get("websites") or [None])[0], hit and hit["hours"], lat, lon, hit and hit["extra"])
    for o in osm:
        if id(o) not in used:
            add(db, "place", o["name"], o["category"], o["address"], o["phone"], o["website"], o["hours"], o["lat"], o["lon"], o["extra"])
    for f in addresses:
        p = f["properties"]
        street = " ".join(filter(None, [p.get("number"), p.get("street")]))
        if not street:
            continue
        if p.get("unit"):
            street += f" #{p['unit']}"
        levels = [l.get("value") for l in (p.get("address_levels") or []) if l]
        city = p.get("postal_city") or (levels[-1] if levels else None)
        state = levels[0] if len(levels) > 1 else None
        lon, lat = f["geometry"]["coordinates"]
        add(db, "address", street, None, ", ".join(filter(None, [city, state, p.get("postcode")])), None, None, None, lat, lon)
    db.commit()
    total = db.execute("SELECT count(*) FROM place").fetchone()[0]
    db.close()
    return total

def main():
    # Anything an earlier run already finished is reused, so running again is quick.
    pbf = f"{DATA}/region.osm.pbf"
    if os.path.exists(pbf) and time.time() - os.path.getmtime(pbf) > 7 * 86400:
        for n in ("region.osm.pbf", "roads.bin", "cameras.json"):
            if os.path.exists(f"{DATA}/{n}"):
                os.remove(f"{DATA}/{n}")
    if not os.path.exists(pbf):
        print("Downloading OpenStreetMap...", flush=True)
        for attempt in range(4):   # the map server is sometimes unreachable for a moment
            try:
                urllib.request.urlretrieve(PBF_URL, pbf + ".part")
                break
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(30)
        os.replace(pbf + ".part", pbf)
    if not (os.path.exists(f"{DATA}/area.osm.pbf") and os.path.exists(f"{DATA}/roads.bin") and os.path.exists(f"{DATA}/cameras.json")):
        extract(pbf, f"{DATA}/area.osm.pbf")
        print("Building roads...", flush=True)
        roads(f"{DATA}/area.osm.pbf", f"{DATA}/roads.bin")
        cameras(f"{DATA}/area.osm.pbf", f"{DATA}/cameras.json")
    pbf = f"{DATA}/area.osm.pbf"
    # Bus and train times. RTD asks you to accept their license, so you download that file yourself
    # (google_transit.zip) into this folder or your Downloads folder, then run this again.
    here = os.path.dirname(os.path.abspath(__file__))
    found = [p for p in (os.path.join(here, "google_transit.zip"), os.path.join(here, "..", "google_transit.zip")) if os.path.exists(p)]
    if os.path.exists(f"{DATA}/transit.bin"):
        os.remove(f"{DATA}/transit.bin")
    if found:
        print("Adding bus and train times...", flush=True)
        transit.build(found[0], f"{DATA}/transit.bin")
    else:
        print("No google_transit.zip found, so this map has no bus and train times.", flush=True)
    print("Reading opening hours...", flush=True)
    osm = OSM()
    osm.apply_file(pbf, locations=True)
    if os.path.exists(f"{DATA}/places.db"):
        os.remove(f"{DATA}/places.db")
    total = build(f"{DATA}/places.db", overture("place"), overture("address"), osm.found)
    with open(f"{DATA}/info.json", "w") as f:
        json.dump({"center": [(W + E) / 2, (S + N) / 2]}, f)
    with zipfile.ZipFile(f"{DATA}/{os.environ.get('REGION', 'region')}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for n in ("info.json", "tiles.pmtiles", "places.db", "roads.bin", "cameras.json", "transit.bin"):
            if not os.path.exists(f"{DATA}/{n}"):
                continue
            z.write(f"{DATA}/{n}", n)
    print(f"Done: {total:,} places and addresses. Pack written.")

if __name__ == "__main__":
    main()

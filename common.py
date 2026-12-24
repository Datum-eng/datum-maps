"""Writes the two files the phone searches and routes with: places.db and roads.bin."""
import array, json, math, re, sqlite3, struct, sys
import osmium

SHORT = {"street":"st","avenue":"ave","av":"ave","boulevard":"blvd","drive":"dr","road":"rd","lane":"ln","court":"ct",
 "circle":"cir","place":"pl","parkway":"pkwy","pky":"pkwy","highway":"hwy","terrace":"ter","trail":"trl",
 "north":"n","south":"s","east":"e","west":"w","northeast":"ne","northwest":"nw","southeast":"se","southwest":"sw",
 "mount":"mt","saint":"st","colorado":"co"}   # keep in step with SHORT in Main.java

def norm(text):
    words = re.findall(r"\w+", (text or "").lower().replace("'", "").replace("\u2019", ""))
    return " ".join(SHORT.get(w, w) for w in words)

def create(path):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE place(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, category TEXT, address TEXT,
      phone TEXT, website TEXT, hours TEXT, lat REAL, lon REAL, extra TEXT);
    CREATE VIRTUAL TABLE fts USING fts4(text, prefix="2,3");
    """)
    return db

def add(db, kind, name, category, address, phone, website, hours, lat, lon, extra=None):
    cur = db.execute("INSERT INTO place VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
                     (kind, name, category, address, phone, website, hours, lat, lon,
                      json.dumps(extra, separators=(",", ":")) if extra else None))
    text = norm(" ".join(x for x in (name, (category or "").replace("_", " "), address) if x))
    db.execute("INSERT INTO fts(docid,text) VALUES(?,?)", (cur.lastrowid, text))

SPEED = {"motorway":65,"trunk":55,"primary":40,"secondary":35,"tertiary":30,"unclassified":25,"residential":25,
         "living_street":10,"service":12}
PATHS = {"footway","path","cycleway","pedestrian","steps","track","bridleway"}
CAR, CARBACK, BIKE, BIKEBACK, FOOT, TOLL, HIGHWAY, DIRT = 1, 2, 4, 8, 16, 32, 64, 128

def height_cm(text):
    """OpenStreetMap maxheight ("4.1", "4.1 m", "13'6\"", "12 ft") in centimetres, or 0 when unreadable."""
    text = (text or "").strip().lower().replace(",", ".")
    m = re.fullmatch(r"(\d+)\s*(?:'|ft|feet)\s*(?:(\d+(?:\.\d+)?)\s*(?:\"|''|in)?)?", text)
    if m:
        cm = int(m[1]) * 30.48 + float(m[2] or 0) * 2.54
    else:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*m?", text)
        cm = float(m[1]) * 100 if m else 0
    return round(cm) if 150 <= cm <= 800 else 0

def weight_100kg(text):
    """OpenStreetMap maxweight ("7.5", "7.5 t", "10 st", "10000 lbs") in hundreds of kilograms, or 0."""
    text = (text or "").strip().lower().replace(",", ".")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(t|st|lbs?|kg)?", text)
    if not m:
        return 0
    kg = float(m[1]) * {None: 1000, "t": 1000, "st": 907.185, "lb": 0.453592, "lbs": 0.453592, "kg": 1}[m[2]]
    return round(kg / 100) if 1000 <= kg <= 100000 else 0

class Roads(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.ids, self.lat, self.lon = {}, array.array("i"), array.array("i")
        self.names, self.name_ids = [""], {"": 0}
        self.edges = []
        self.way_of = []      # OSM way id of each edge, for turn restrictions
        self.rules = []       # (from way, via node, to way, is an "only" rule)
        self.limits = {}      # edge -> (max height cm, max weight 100 kg, no lorries)
        self.bars = {}        # OSM node id -> max height cm, for height barriers across a road
    def node(self, n):
        if "maxheight" in n.tags:
            high = height_cm(n.tags["maxheight"])
            if high:
                self.bars[n.id] = high
    def relation(self, r):
        t = r.tags
        rule = t.get("restriction:motorcar") or t.get("restriction") or ""
        if t.get("type") != "restriction" or not rule.startswith(("no_", "only_")) or "motorcar" in t.get("except", ""):
            return
        roles = {}
        for m in r.members:
            roles.setdefault((m.role, m.type), []).append(m.ref)
        via = roles.get(("via", "n"))
        if not via:
            return   # restrictions through a whole connecting way are not handled
        for a in roles.get(("from", "w"), []):
            for b in roles.get(("to", "w"), []):
                self.rules.append((a, via[0], b, rule.startswith("only_")))

    def banned(self):
        """Pairs of (arriving direction, leaving direction) a car may not take."""
        touch = {}
        for e, edge in enumerate(self.edges):
            touch.setdefault(edge[0], []).append(2 * e)       # slot 2e leaves edge start
            touch.setdefault(edge[1], []).append(2 * e + 1)   # slot 2e+1 leaves edge end
        out = set()
        for a, via, b, only in self.rules:
            v = self.ids.get(via)
            leaving = touch.get(v, [])
            arriving = [s ^ 1 for s in leaving if self.way_of[s >> 1] == a]
            targets = [s for s in leaving if self.way_of[s >> 1] == b]
            if not targets:
                continue
            for i in arriving:
                for o in leaving:
                    if (o not in targets) if only else (o in targets and (a != b or o == i ^ 1)):
                        out.add((i, o))
        return sorted(out)

    def node_index(self, n):
        i = self.ids.get(n.ref)
        if i is None:
            i = self.ids[n.ref] = len(self.lat)
            self.lat.append(round(n.location.lat * 1e6))
            self.lon.append(round(n.location.lon * 1e6))
        return i
    def way(self, w):
        t = w.tags
        kind = t.get("highway", "").replace("_link", "")
        if (kind not in SPEED and kind not in PATHS) or t.get("access") in ("no", "private") or t.get("area") == "yes":
            return
        flags = 0
        oneway = t.get("oneway") or ("yes" if kind == "motorway" or t.get("junction") == "roundabout" else "no")
        if kind in SPEED:
            flags |= (CAR if oneway != "-1" else 0) | (CARBACK if oneway not in ("yes", "1", "true") else 0)
        if kind not in ("motorway", "trunk", "steps") and t.get("bicycle") != "no" and (kind != "footway" or t.get("bicycle") == "yes"):
            both = oneway not in ("yes", "1", "true", "-1") or t.get("oneway:bicycle") == "no"
            flags |= (BIKE if both or oneway != "-1" else 0) | (BIKEBACK if both or oneway == "-1" else 0)
        if kind not in ("motorway", "trunk") and t.get("foot") != "no":
            flags |= FOOT
        if not flags:
            return
        if t.get("toll") == "yes":
            flags |= TOLL
        if kind in ("motorway", "trunk"):
            flags |= HIGHWAY
        if t.get("surface") in ("unpaved", "gravel", "fine_gravel", "dirt", "ground", "earth", "sand", "mud", "compacted") or t.get("highway") == "track":
            flags |= DIRT
        speed = SPEED.get(kind, 10)
        m = re.match(r"(\d+)\s*(mph)?", t.get("maxspeed", ""))
        if m and kind in SPEED:
            speed = min(85, max(5, round(int(m[1]) * (1 if m[2] else 0.621)))) + 128   # 128 marks a posted limit
        def intern(text):
            if text not in self.name_ids:
                self.name_ids[text] = len(self.names)
                self.names.append(text)
            return self.name_ids[text]
        name = intern(t.get("name") or t.get("ref") or "")
        forward = intern(t.get("turn:lanes:forward") or (t.get("turn:lanes") if oneway != "-1" else None) or "")
        backward = intern(t.get("turn:lanes:backward") or (t.get("turn:lanes") if oneway == "-1" else None) or "")
        pts = [n for n in w.nodes if n.location.valid()]
        high = height_cm(t.get("maxheight:physical") or t.get("maxheight"))
        heavy = weight_100kg(t.get("maxweight"))
        no_lorry = 1 if t.get("hgv") == "no" else 0
        for a, b in zip(pts, pts[1:]):
            bar = min((x for x in (high, self.bars.get(a.ref, 0), self.bars.get(b.ref, 0)) if x), default=0)
            if bar or heavy or no_lorry:
                self.limits[len(self.edges)] = (bar, heavy, no_lorry)
            i, j = self.node_index(a), self.node_index(b)
            metres = math.hypot((self.lat[i] - self.lat[j]) * 0.111, (self.lon[i] - self.lon[j]) * 0.111 * math.cos(math.radians(self.lat[i] / 1e6)))
            self.edges.append((i, j, name, flags, speed, metres, forward, backward))
            self.way_of.append(w.id)

    def save(self, path):
        def big(a):
            if sys.byteorder == "little":
                a.byteswap()
            return a.tobytes()
        e = self.edges
        with open(path, "wb") as f:
            f.write(b"HMG3" + struct.pack(">iii", len(self.lat), len(e), len(self.names)))
            for n in self.names:
                raw = n.encode()[:60000]
                f.write(struct.pack(">H", len(raw)) + raw)
            f.write(big(array.array("i", self.lat)))
            f.write(big(array.array("i", self.lon)))
            for col in (0, 1, 2):
                f.write(big(array.array("i", (x[col] for x in e))))
            f.write(bytes(x[3] for x in e))
            f.write(bytes(x[4] for x in e))
            f.write(big(array.array("f", (x[5] for x in e))))
            for col in (6, 7):
                f.write(big(array.array("i", (x[col] for x in e))))
            pairs = self.banned()
            f.write(struct.pack(">i", len(pairs)))
            f.write(big(array.array("i", (v for pair in pairs for v in pair))))
            # truck limits go last, so that older apps simply stop before them
            f.write(b"LIM1" + struct.pack(">i", len(self.limits)))
            for edge, limit in self.limits.items():
                f.write(struct.pack(">iHHB", edge, *limit))
        print(f"Truck limits: {len(self.limits):,} segments")

def roads(pbf, out):
    r = Roads()
    r.apply_file(pbf, locations=True)
    r.save(out)
    print(f"Roads: {len(r.edges):,} segments")

def cameras(pbf, out):
    """Fixed cameras people have mapped in OpenStreetMap: plate readers (Flock and others), speed, red light."""
    class Enforcement(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.devices = {}
        def relation(self, r):
            kind = {"maxspeed": "speed", "traffic_signals": "redlight"}.get(r.tags.get("enforcement"))
            if r.tags.get("type") == "enforcement" and kind:
                for m in r.members:
                    if m.type == "n" and m.role == "device":
                        self.devices[m.ref] = kind
    class Nodes(osmium.SimpleHandler):
        def __init__(self, devices):
            super().__init__()
            self.devices, self.found = devices, []
        def node(self, n):
            t = n.tags
            kind = self.devices.get(n.id)
            if t.get("surveillance:type", "").upper() == "ALPR":
                maker = (t.get("manufacturer", "") + t.get("brand", "")).lower()
                kind = "flock" if "flock" in maker else "plate"
            elif t.get("highway") == "speed_camera":
                kind = "speed"
            if not kind:
                kind = {"traffic_signals": "signal", "stop": "stop"}.get(t.get("highway"))
            if kind and n.location.valid():
                self.found.append([round(n.location.lat, 6), round(n.location.lon, 6), kind])
    e = Enforcement()
    e.apply_file(pbf)
    nodes = Nodes(e.devices)
    nodes.apply_file(pbf)
    with open(out, "w") as f:
        json.dump(nodes.found, f, separators=(",", ":"))
    print(f"Cameras, stoplights and stop signs: {len(nodes.found):,}")

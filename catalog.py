"""Merges the details of freshly built packs into the list the app reads. Regions that failed keep their old entry."""
import glob, json
try:
    old = {r["id"]: r for r in json.load(open("old/catalog.json"))}
except (OSError, ValueError):
    old = {}
for f in glob.glob("new/**/*.json", recursive=True):
    r = json.load(open(f))
    old[r["id"]] = r
regions = json.load(open("regions.json"))
for r in regions:   # the app needs each area's outline to offer it when you look there
    if r["id"] in old and "bbox" in r:
        old[r["id"]]["bbox"] = r["bbox"]
order = [r["id"] for r in regions]
with open("catalog.json", "w") as out:
    json.dump([old[i] for i in order if i in old], out)

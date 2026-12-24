"""Merges the details of freshly built packs into the list the app reads. Regions that failed keep their old entry."""
import glob, json
try:
    old = {r["id"]: r for r in json.load(open("old/catalog.json"))}
except (OSError, ValueError):
    old = {}
for f in glob.glob("new/**/*.json", recursive=True):
    r = json.load(open(f))
    old[r["id"]] = r
order = [r["id"] for r in json.load(open("regions.json"))]
with open("catalog.json", "w") as out:
    json.dump([old[i] for i in order if i in old], out)

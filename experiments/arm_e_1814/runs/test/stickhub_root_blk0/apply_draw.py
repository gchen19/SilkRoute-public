"""Helper: write the draw list + per-part roles into the spec copy."""
import json, sys
SPEC = "stickhub_root_blk0.spec.json"
s = json.load(open(SPEC))
DRAW = json.load(open(sys.argv[1]))
s["draw"] = DRAW["draw"]
roles = DRAW.get("roles", {})
for p in s["parts"]:
    p.pop("role", None)
    if p["ref"] in roles:
        p["role"] = roles[p["ref"]]
json.dump(s, open(SPEC, "w"), indent=1)
print("draw entries:", len(s["draw"]))

"""Build the spec once and print the user_pose diagnostics (declines / adopted / stretched)."""
import json, sys
from pathlib import Path
from kicad_mcp.authoring.sch.entry import build_sch
spec = json.loads(Path("stickhub_root_blk5.spec.json").read_text())
Path("diagbuild").mkdir(exist_ok=True)
res = build_sch(spec, Path("diagbuild/x.kicad_sch"), preserve_edits=False, engine="sch_gd",
                sch_gd_levers={"use_plan": True})
print("keys:", sorted(res.keys()))
def walk(o, depth=0):
    if isinstance(o, dict):
        if o.get("component") == "user_pose" or "user_pose" in str(o.get("template", "")):
            print(json.dumps(o, default=str)[:400])
        for v in o.values(): walk(v, depth+1)
    elif isinstance(o, (list, tuple)):
        for v in o: walk(v, depth+1)
walk(res)

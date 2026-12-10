#!/bin/bash
# usage: run.sh drawfile tag
cd ~/SilkRoute/experiments/arm_e_1814/runs/test/stickhub_root_blk0
~/SilkRoute/kicad_mcp/.venv/bin/python apply_draw.py "$1" || exit 1
timeout 1200 env PYTHONPATH=~/SilkRoute/kicad_mcp ~/SilkRoute/kicad_mcp/.venv/bin/python \
  ~/SilkRoute/experiments/arm_e_1814/check.py stickhub_root_blk0.spec.json build --name stickhub_root_blk0 > "check_$2.json" 2> "check_$2.err"
echo "exit $?"
PYTHONPATH=~/SilkRoute/kicad_mcp ~/SilkRoute/kicad_mcp/.venv/bin/python -c \
  "from kicad_mcp.rendering import render_schematic; render_schematic('build/stickhub_root_blk0.kicad_sch', 'build/stickhub_root_blk0.png', crop=True, dpi=120)"
cp build/stickhub_root_blk0.png "render_$2.png"
~/SilkRoute/kicad_mcp/.venv/bin/python - "$2" <<'PY'
import json,sys
r=json.load(open(f"check_{sys.argv[1]}.json"))
print({k:r[k] for k in ("seconds","parity","total","matched","extra","erc_errors")})
l2=r["layer2"]
for k,v in l2.items():
    if k in ("engaged",): print("engaged:", [(e.get("template"), e.get("anchor_ref")) for e in v])
    elif k=="fell_back_to_generic": print(k, v)
    else: print(k, json.dumps(v)[:3000])
PY

import sys
from kicad_mcp.rendering import render_schematic
from PIL import Image
render_schematic('build/stickhub_root_blk0.kicad_sch', 'zoom.png', crop=True, dpi=300)
im=Image.open('zoom.png'); w,h=im.size
# find U1 left edge roughly: crop right-middle band
im.crop((int(w*0.45),int(h*0.3),int(w*0.75),int(h*0.5))).save(sys.argv[1])

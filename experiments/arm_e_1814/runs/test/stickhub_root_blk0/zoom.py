import sys
from kicad_mcp.rendering import render_schematic
from PIL import Image
render_schematic('build/stickhub_root_blk0.kicad_sch', 'zoom.png', crop=True, dpi=300)
im=Image.open('zoom.png'); w,h=im.size; print(w,h)
fr=float(sys.argv[1]) if len(sys.argv)>1 else 0.7
im.crop((0,0,int(w*fr),h//2+50)).save('zoom_top.png'); im.crop((0,h//2-50,int(w*fr),h)).save('zoom_bot.png')

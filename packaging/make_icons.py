#!/usr/bin/env python3
"""Gera softphone/ui/assets/icon-<n>.png a partir de logo.png (cantos arredondados, margem).

Uso:  python packaging/make_icons.py   (precisa de Pillow; só para desenvolvimento, não é dependência do app)
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
CONTENT = 0.94      # fração do quadrado ocupada pelo desenho (o resto é margem preta)
RADIUS = 0.20       # raio dos cantos, em fração do lado

src = Image.open(ROOT / "logo.png").convert("RGB")
side = min(src.size)
left, top = (src.width - side) // 2, (src.height - side) // 2
src = src.crop((left, top, left + side, top + side)).resize((1024, 1024), Image.LANCZOS)

inner = round(1024 * CONTENT)
canvas = Image.new("RGB", (1024, 1024), (0, 0, 0))
off = (1024 - inner) // 2
canvas.paste(src.resize((inner, inner), Image.LANCZOS), (off, off))

mask = Image.new("L", (4096, 4096), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, 4095, 4095), radius=int(4096 * RADIUS), fill=255)
icon = canvas.convert("RGBA")
icon.putalpha(mask.resize((1024, 1024), Image.LANCZOS))

out = ROOT / "softphone" / "ui" / "assets"
out.mkdir(parents=True, exist_ok=True)
for n in SIZES:
    icon.resize((n, n), Image.LANCZOS).save(out / f"icon-{n}.png", optimize=True)
# ícone do executável Windows (.ico com vários tamanhos)
icon.save(out.parent.parent.parent / "packaging" / "app.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
print("ok:", ", ".join(str(n) for n in SIZES))

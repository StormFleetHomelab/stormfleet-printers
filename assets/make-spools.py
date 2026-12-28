#!/usr/bin/env python3
"""Produce per-colour spool variants from the generated master spool art.

Pipeline: edge flood-fill keying of the white background (same method as
the hero image), hue-mask the orange filament pack, then remap the pack
to each tray colour by luminance ratio so strand texture and sheen
survive. Flanges stay neutral gray on every variant. Run it in this folder: it reads spool-master.webp and writes spool-master.png plus the six colour variants next to it.
"""
import os
import numpy as np
from PIL import Image
from scipy import ndimage

HERE = os.path.dirname(os.path.abspath(__file__))
MASTER = os.path.join(HERE, "spool-master.webp")
OUT_SIZE = 520

TARGETS = {
    "blue":   "#2850E0",
    "yellow": "#FFF144",
    "black":  "#161616",
    "white":  "#FFFFFF",
    "red":    "#F72323",
    "gray":   "#898989",
}

def hex2rgb(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)

img = Image.open(MASTER).convert("RGB")
rgb = np.asarray(img).astype(np.float64)
H, W = rgb.shape[:2]
print("master", img.size)

# --- 1. Key out the white background (border-connected near-white) ---
near_white = rgb.min(axis=2) >= 242
lab, n = ndimage.label(near_white)
border_labels = set(np.unique(np.concatenate([lab[0, :], lab[-1, :], lab[:, 0], lab[:, -1]]))) - {0}
bg = np.isin(lab, list(border_labels))
fg = ~bg
fg = ndimage.binary_erosion(fg, iterations=1)          # shave anti-aliased fringe
alpha = ndimage.gaussian_filter(fg.astype(np.float64), sigma=1.0)
alpha = np.clip(alpha, 0, 1)
# Unblend white from partial-alpha edge pixels
a3 = alpha[..., None]
unblended = np.where(a3 > 0.01, (rgb - (1 - a3) * 255.0) / np.maximum(a3, 0.01), rgb)
rgb = np.clip(unblended, 0, 255)

# --- 2. Mask the orange filament pack (incl. its warm reflections) ---
hsv = np.asarray(img.convert("HSV")).astype(np.float64)
hue_deg = hsv[..., 0] * 360.0 / 255.0
sat = hsv[..., 1] / 255.0
core = (hue_deg >= 8) & (hue_deg <= 48) & (sat >= 0.16) & (alpha > 0.5)
loose = (hue_deg >= 4) & (hue_deg <= 56) & (sat >= 0.08) & (alpha > 0.5)
lab, n = ndimage.label(loose)
sizes = ndimage.sum(loose, lab, range(1, n + 1))
# Keep ONLY the largest component: it is the filament pack. Every other
# warm-toned component is a reflection on the hub cylinder, window
# spokes, or flange rims, and those parts must stay neutral gray.
biggest = int(np.argmax(sizes)) + 1
print("pack component:", biggest, int(sizes[biggest - 1]), "px; next largest dropped:",
      sorted((int(s) for s in sizes), reverse=True)[1:4])
pack = lab == biggest
pack = ndimage.binary_fill_holes(pack)
pack = ndimage.binary_dilation(pack, iterations=2) & (alpha > 0.3)
print("pack pixels:", int(pack.sum()))

lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
L0 = np.median(lum[pack])
print("pack median luminance:", round(float(L0), 1))
blend = ndimage.gaussian_filter(pack.astype(np.float64), sigma=1.5)[..., None]

def save_variant(name, out_rgb):
    out = np.dstack([out_rgb, alpha * 255.0]).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(out, "RGBA")
    im = im.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS)
    path = os.path.join(HERE, f"spool-{name}.png")
    im.save(path)
    print("wrote", path, os.path.getsize(path), "bytes")

# master (orange, keyed) for reference
save_variant("master", rgb)

# --- 3. Recolor the pack per tray colour, luminance-led ---
scale = (lum / L0)[..., None]
GAIN = {"white": 0.93}  # keep white's strand shading from blowing out
for name, hexcol in TARGETS.items():
    t = hex2rgb(hexcol) * GAIN.get(name, 1.0)
    mapped = t[None, None, :] * np.power(scale, 0.95)
    mapped = np.clip(mapped, 0, 255)
    out = rgb * (1 - blend) + mapped * blend
    save_variant(name, out)

# --- 4. Debug: mask overlay + contact sheet over dashboard navy ---
dbg = rgb.copy()
dbg[pack] = dbg[pack] * 0.35 + np.array([255.0, 0.0, 255.0]) * 0.65
Image.fromarray(dbg.clip(0, 255).astype(np.uint8)).resize((640, 640)).save(
    os.path.join(HERE, "spool-mask-debug.png"))

sheet = Image.new("RGB", (OUT_SIZE * 4, OUT_SIZE * 2), (7, 22, 52))
for i, name in enumerate(["master"] + list(TARGETS)):
    v = Image.open(os.path.join(HERE, f"spool-{name}.png"))
    cell = Image.new("RGBA", (OUT_SIZE, OUT_SIZE), (7, 22, 52, 255))
    cell.alpha_composite(v)
    sheet.paste(cell.convert("RGB"), ((i % 4) * OUT_SIZE, (i // 4) * OUT_SIZE))
sheet.save(os.path.join(HERE, "spool-contact-sheet.png"))
print("wrote contact sheet")

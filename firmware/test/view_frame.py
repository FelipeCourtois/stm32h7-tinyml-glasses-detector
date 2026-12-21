"""Convert a raw RGB565 frame dump (little-endian, OV2640 LBYTE_FIRST) to PNG.

Usage: python view_frame.py frame.raw [width height]   (default 320 240)
"""
import sys

import numpy as np
from PIL import Image

filename = sys.argv[1] if len(sys.argv) > 1 else "frame.raw"
width = int(sys.argv[2]) if len(sys.argv) > 2 else 320
height = int(sys.argv[3]) if len(sys.argv) > 3 else 240

raw = np.fromfile(filename, dtype=np.uint8)
print(f"File size: {len(raw)} bytes")

# R(15:11) G(10:5) B(4:0); a little-endian host reads the bytes as-is.
rgb565 = np.frombuffer(raw, dtype=np.uint16).reshape(height, width)
r = ((rgb565 >> 11) & 0x1F) * 255 // 31
g = ((rgb565 >> 5) & 0x3F) * 255 // 63
b = (rgb565 & 0x1F) * 255 // 31

img = np.stack([r, g, b], axis=-1).astype(np.uint8)
out = filename.rsplit(".", 1)[0] + ".png"
Image.fromarray(img).save(out)
print(f"Saved: {out}")

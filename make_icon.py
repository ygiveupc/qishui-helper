# -*- coding: utf-8 -*-
"""生成应用图标 app_icon.ico（仅依赖 Pillow）。"""
import os
from PIL import Image, ImageDraw

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_icon.ico")
size = 256
img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=(13, 24, 42, 255))
d.ellipse((44, 44, size - 44, size - 44), fill=(16, 185, 129, 255))
# 播放三角
d.polygon([(104, 82), (104, 174), (178, 128)], fill=(255, 255, 255, 255))
img.save(OUT, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
print("icon ok ->", OUT)

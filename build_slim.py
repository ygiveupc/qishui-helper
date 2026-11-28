# -*- coding: utf-8 -*-
"""从已有运行环境构建精简自包含运行环境 runtime_slim。

用法：
    python build_slim.py <源运行环境目录>

源目录结构应为：
    <SRC>/pybase/                 基础 Python 解释器（python.exe 等）
    <SRC>/venv/Lib/site-packages/ 已安装好 OCR 依赖的完整包
    <SRC>/qishui_auto.py          自动化脚本

产物写到脚本同级的 runtime_slim/，供 attach_payload.py 打包进 exe。
"""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "runtime_src")
DST = os.path.join(ROOT, "runtime_slim")
SP = os.path.join(SRC, "venv", "Lib", "site-packages")

if not os.path.isdir(SRC):
    sys.exit(f"源运行环境不存在：{SRC}\n用法：python build_slim.py <源运行环境目录>")

if os.path.exists(DST):
    shutil.rmtree(DST)
os.makedirs(DST, exist_ok=True)

# 1) 基础解释器
shutil.copytree(os.path.join(SRC, "pybase"), os.path.join(DST, "pybase"))
print("pybase done")

# 2) 精简 site-packages：只保留 OCR 依赖链
KEEP_DIRS = [
    "cv2", "numpy", "numpy.libs", "onnxruntime", "rapidocr_onnxruntime",
    "PIL", "shapely", "shapely.libs", "pyclipper", "yaml", "six.py",
    "google", "flatbuffers", "coloredlogs", "humanfriendly", "sympy", "mpmath",
    "packaging", "pyparsing", "typing_extensions", "six-1.17.0.dist-info",
]
KEEP_PREFIX = [
    "numpy-", "opencv_python-", "onnxruntime-", "rapidocr_onnxruntime-",
    "Pillow-", "Shapely-", "PyYAML-", "pyclipper-", "six-", "flatbuffers-",
    "coloredlogs-", "humanfriendly-", "sympy-", "mpmath-", "packaging-",
    "pyparsing-", "typing_extensions-",
]
sp_dst = os.path.join(DST, "site-packages")
os.makedirs(sp_dst, exist_ok=True)
for name in os.listdir(SP):
    src = os.path.join(SP, name)
    if name in KEEP_DIRS or any(name.startswith(p) for p in KEEP_PREFIX):
        dst = os.path.join(sp_dst, name)
        try:
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        except Exception as e:
            print("skip", name, e)
print("site-packages done")

# 3) 脚本
shutil.copy2(os.path.join(SRC, "qishui_auto.py"), os.path.join(DST, "qishui_auto.py"))
print("ALL DONE ->", DST)

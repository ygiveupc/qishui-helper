# -*- coding: utf-8 -*-
"""把精简运行环境压缩后附加到 exe 尾部，供首次运行自解压。

用法：
    python attach_payload.py <exe 路径>

从脚本同级的 runtime_slim/ 读取运行环境，压缩后追加到 exe 末尾。
重复执行会先剥离旧 payload。
"""
import os
import struct
import sys
import zipfile
import io

ROOT = os.path.dirname(os.path.abspath(__file__))
EXE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist", "汽水广告助手.exe")
SRC = os.path.join(ROOT, "runtime_slim")
MAGIC = b"QSHRTPAYLOAD_V1"

if not os.path.isfile(EXE):
    sys.exit(f"exe 不存在：{EXE}\n请先构建 exe，或用法：python attach_payload.py <exe 路径>")
if not os.path.isdir(SRC):
    sys.exit(f"runtime_slim 不存在：{SRC}\n请先运行 build_slim.py")

# 先剥离旧 payload（若重复执行）
with open(EXE, "rb") as f:
    data = f.read()
idx = data.rfind(MAGIC)
if idx >= 0:
    print("发现旧 payload，剥离中...")
    data = data[:idx - 8]
    with open(EXE, "wb") as f:
        f.write(data)

# 压缩 runtime_slim
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for root, dirs, files in os.walk(SRC):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, SRC).replace("\\", "/")
            zf.write(full, rel)
payload = buf.getvalue()
print("payload 大小: %.1f MB" % (len(payload) / 1024 / 1024))

# 附加：zip + 8字节长度 + magic
with open(EXE, "ab") as f:
    f.write(payload)
    f.write(struct.pack(">Q", len(payload)))
    f.write(MAGIC)
print("附加完成，exe 总大小: %.1f MB" % (os.path.getsize(EXE) / 1024 / 1024))

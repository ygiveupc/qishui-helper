# -*- coding: utf-8 -*-
"""汽水广告助手 GUI：实时画面、日期、已看广告数、环境检测。"""
import json
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime

from PyQt5.QtCore import Qt, QThread, pyqtSignal as Signal, QTimer
from PyQt5.QtGui import QImage, QPixmap, QIcon
from PyQt5.QtWidgets import (
    QApplication, QWidget, QMainWindow, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QPlainTextEdit, QFrame, QSizePolicy, QFileDialog,
    QProgressBar
)

# PyInstaller 冻结后 sys._MEIPASS 是解包目录
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
ICON_PATH = os.path.join(BASE, "app_icon.ico")


def set_dark_titlebar(win_id):
    """用 Windows DWM API 把原生标题栏改成深色，与界面主题一致。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = wintypes.HWND(int(win_id))
        value = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win10 20H1+)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass
APPDATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "QishuiHelper")
os.makedirs(APPDATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(APPDATA_DIR, "config.json")
DEBUG_DIR = os.path.join(APPDATA_DIR, "debug_clicks")

# ---- 自包含运行环境：首次运行从 exe 尾部解压 OCR 环境 ----
PAYLOAD_MAGIC = b"QSHRTPAYLOAD_V1"
EMBEDDED_RUNTIME = os.path.join(APPDATA_DIR, "runtime")


def _writable_dir(path):
    """测试目录是否可写。"""
    try:
        os.makedirs(path, exist_ok=True)
        t = os.path.join(path, ".wtest.tmp")
        with open(t, "w") as f:
            f.write("x")
        os.remove(t)
        return True
    except Exception:
        return False


def _extract_embedded_runtime(progress=None):
    """从 exe 尾部读取内嵌 zip 并解压；目标目录优先 APPDATA，不可写则退回 exe 同级。"""
    global EMBEDDED_RUNTIME
    if not getattr(sys, "frozen", False):
        return False
    exe = sys.executable
    # 选择可写目标目录
    for cand in [os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "QishuiHelper", "runtime"),
                 os.path.join(exe_dir() if "exe_dir" in globals() else os.path.dirname(exe), ".qishui_runtime")]:
        if _writable_dir(cand):
            EMBEDDED_RUNTIME = cand
            break
    try:
        with open(exe, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            tail_len = min(size, 64 * 1024 * 1024)
            f.seek(size - tail_len)
            tail = f.read()
        idx = tail.rfind(PAYLOAD_MAGIC)
        if idx < 0:
            return False
        mark_pos = size - tail_len + idx
        with open(exe, "rb") as f:
            f.seek(mark_pos - 8)
            zip_size = struct.unpack(">Q", f.read(8))[0]
            f.seek(mark_pos - 8 - zip_size)
            payload = f.read(zip_size)
        tmp = EMBEDDED_RUNTIME + ".tmp"
        if os.path.exists(tmp):
            shutil_rmtree(tmp)
        os.makedirs(tmp, exist_ok=True)
        with zipfile.ZipFile(__import__("io").BytesIO(payload)) as zf:
            infos = zf.infolist()
            total_bytes = sum(max(i.file_size, 1) for i in infos) or 1
            extracted = 0
            last_pct = -1
            # 逐文件解压并按字节数回报进度（比 extractall 慢约 5%，但能显示真实进度）
            for i, info in enumerate(infos, 1):
                zf.extract(info, tmp)
                extracted += max(info.file_size, 1)
                if progress:
                    pct = int(extracted * 100 / total_bytes)
                    if pct != last_pct:
                        progress(pct, i, len(infos))
                        last_pct = pct
        if os.path.exists(EMBEDDED_RUNTIME):
            shutil_rmtree(EMBEDDED_RUNTIME)
        os.rename(tmp, EMBEDDED_RUNTIME)
        if progress:
            progress(100, len(infos), len(infos))
        return True
    except Exception:
        try:
            if os.path.exists(EMBEDDED_RUNTIME + ".tmp"):
                shutil_rmtree(EMBEDDED_RUNTIME + ".tmp")
        except Exception:
            pass
        return False


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


RUNTIME_EXTRACTED = False


def ensure_runtime():
    """确保有可用的运行环境：校验已解压环境是否为当前版本，否则重新解压。"""
    global RUNTIME_EXTRACTED
    py = os.path.join(EMBEDDED_RUNTIME, "pybase", "python.exe")
    sp = os.path.join(EMBEDDED_RUNTIME, "site-packages")
    script = os.path.join(EMBEDDED_RUNTIME, "qishui_auto.py")
    complete = os.path.isfile(py) and os.path.isdir(sp) and os.path.isfile(script)
    if complete:
        # 版本自校验：旧版解压环境缺少内置 VC++ 运行库，需要重新解压以升级
        try:
            with open(script, "r", encoding="utf-8", errors="ignore") as f:
                if "QSH_RUNTIME_V7" in f.read():
                    return
        except Exception:
            pass
    # 尝试从 exe 尾部解压（含升级场景）
    if _extract_embedded_runtime():
        RUNTIME_EXTRACTED = True

ADB_CANDIDATES = [
    os.path.join(BASE, "adb.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe"),
    os.path.join(os.environ.get("ANDROID_HOME", ""), "platform-tools", "adb.exe"),
    os.path.join(os.environ.get("ANDROID_SDK_ROOT", ""), "platform-tools", "adb.exe"),
    "C:\\platform-tools\\adb.exe",
]

# ---- 设备通道：ADB（安卓）或 HDC（HarmonyOS NEXT） ----
import glob
DEVICE_CHANNEL = "adb"     # 检测结果："adb" / "hdc"
HDC_EXE = ""
HDC_TARGET = ""


def hdc_usb_target(exe):
    """若该 hdc.exe 能列出 USB Connected 设备，返回 (exe, 序列号)，否则 None。"""
    if not exe or not os.path.isfile(exe):
        return None
    try:
        r = subprocess.run(
            [exe, "list", "targets", "-v"], capture_output=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = r.stdout.decode("utf-8", "ignore")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "USB" and parts[2] == "Connected":
                return exe, parts[0]
    except Exception:
        pass
    return None


def find_hdc():
    """返回 (hdc.exe, 首个USB Connected目标)；找不到返回 (None, None)。
    只查固定路径，绝不递归扫描 DevEco 大目录（否则要几十秒）。"""
    cands = []
    cfg = os.environ.get("HDC_EXE", "")
    if cfg:
        cands.append(cfg)
    # 打包后 hdc.exe 内置在 BASE 根目录，第一优先
    cands.append(os.path.join(BASE, "hdc.exe"))
    # DevEco Studio 常见固定安装路径
    for pf in [r"C:\Program Files\Huawei\DevEco Studio",
               r"C:\Program Files (x86)\Huawei\DevEco Studio",
               os.environ.get("DEVECO_SDK_HOME", "")]:
        if pf:
            cands.append(os.path.join(pf, "sdk", "default", "openharmony", "toolchains", "hdc.exe"))
    seen = set()
    for exe in cands:
        norm = os.path.normcase(os.path.abspath(exe))
        if not exe or norm in seen or not os.path.isfile(exe):
            continue
        seen.add(norm)
        found = hdc_usb_target(exe)
        if found:
            return found
    return None, None

frame_lock = threading.Lock()
latest_frame = None       # cv2 BGR ndarray
latest_frame_id = 0
latest_size = (1080, 2400)


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def find_adb():
    cfg = load_config()
    saved = cfg.get("adb_path", "")
    if saved and os.path.isfile(saved):
        return saved
    for p in ADB_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None


ADB_EXE = find_adb()


def exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_child_runtime():
    """返回 (python.exe, qishui_auto.py, pythonpath)。
    优先用内嵌解压的精简 runtime，其次 exe 旁的旧 runtime；
    完全不依赖系统/WorkBuddy 的 Python 路径，拷到新电脑也能跑。"""
    d = exe_dir() if "exe_dir" in globals() else os.path.dirname(sys.executable)
    candidates = []
    # 1) 内嵌解压出来的精简运行环境（APPDATA/runtime）
    candidates.append((
        os.path.join(EMBEDDED_RUNTIME, "pybase", "python.exe"),
        os.path.join(EMBEDDED_RUNTIME, "qishui_auto.py"),
        os.path.join(EMBEDDED_RUNTIME, "site-packages"),
    ))
    # 2) exe 旁的旧运行环境
    rt = os.path.join(d, "汽水广告助手_runtime")
    candidates.append((
        os.path.join(rt, "pybase", "python.exe"),
        os.path.join(rt, "qishui_auto.py"),
        os.path.join(rt, "venv", "Lib", "site-packages"),
    ))
    candidates.append((
        os.path.join(rt, "venv", "Scripts", "python.exe"),
        os.path.join(rt, "qishui_auto.py"),
        os.path.join(rt, "venv", "Lib", "site-packages"),
    ))
    for pybase, script, sp in candidates:
        if os.path.isfile(pybase) and os.path.isfile(script):
            # 若显式路径不存在，按 python.exe 所在结构推导 site-packages
            if not sp or not os.path.isdir(sp):
                root = os.path.dirname(os.path.dirname(os.path.abspath(pybase)))
                for guess in [os.path.join(root, "site-packages"),
                              os.path.join(root, "Lib", "site-packages")]:
                    if os.path.isdir(guess):
                        sp = guess
                        break
            site_packages = sp if (sp and os.path.isdir(sp)) else None
            return pybase, script, site_packages
    return None, None, None


# 运行环境状态：模块加载时先做一次快速校验（不阻塞），必要时由 GUI 后台解压
RUNTIME_READY = False
RUNTIME_ERROR = ""
RUNTIME_EXTRACT_MSG = ""


def probe_runtime():
    """快速判断当前环境是否就绪，不触发解压；同时检查关键依赖是否真的存在。"""
    py = os.path.join(EMBEDDED_RUNTIME, "pybase", "python.exe")
    sp = os.path.join(EMBEDDED_RUNTIME, "site-packages")
    script = os.path.join(EMBEDDED_RUNTIME, "qishui_auto.py")
    if not (os.path.isfile(py) and os.path.isdir(sp) and os.path.isfile(script)):
        return False
    # 关键模块必须存在，避免空目录/半解压被误判为就绪
    for rel in ["cv2/cv2.pyd", "numpy/__init__.py",
                "rapidocr_onnxruntime/__init__.py",
                "onnxruntime/capi/onnxruntime_pybind11_state.pyd"]:
        if not os.path.exists(os.path.join(sp, rel.replace("/", os.sep))):
            return False
    try:
        with open(script, "r", encoding="utf-8", errors="ignore") as f:
            return "QSH_RUNTIME_V7" in f.read()
    except Exception:
        return False


RUNTIME_READY = probe_runtime()
if not RUNTIME_READY and getattr(sys, "frozen", False):
    RUNTIME_EXTRACT_MSG = "首次运行需要安装运行环境（约 100MB），请稍候…"
CHILD_PY, CHILD_SCRIPT, CHILD_PYTHONPATH = find_child_runtime()


def run_device(args, binary=False, timeout=20):
    """按当前通道执行命令。args 为 adb 风格参数，HDC 下自动转换。"""
    global DEVICE_CHANNEL, HDC_EXE, HDC_TARGET
    if DEVICE_CHANNEL == "hdc":
        if not HDC_EXE or not os.path.isfile(HDC_EXE):
            HDC_EXE, HDC_TARGET = find_hdc()
            if not HDC_EXE:
                return None
        base = [HDC_EXE]
        if HDC_TARGET:
            base += ["-t", HDC_TARGET]
        a = list(args)
        # 点击映射
        if a[:3] == ["shell", "input", "tap"] and len(a) >= 5:
            a = ["shell", "uinput", "-T", "-c", a[3], a[4]]
        elif len(a) >= 2 and a[0] == "shell" and "uiautomator" in a:
            return None
        elif a[:2] == ["shell", "wm"]:
            return ""
        # HDC 截图：snapshot_display 落盘 + file recv 拉回（带短重试，避免偶发空文件）
        if a[:2] == ["exec-out", "screencap"]:
            import tempfile
            remote = "/data/local/tmp/qsh_snap.jpeg"
            local = os.path.join(tempfile.gettempdir(), "qshui_gui_snap.jpeg")
            for attempt in range(2):
                try:
                    if os.path.exists(local):
                        os.remove(local)
                    subprocess.run(base + ["shell", "snapshot_display", "-f", remote],
                                   capture_output=True, timeout=timeout,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    subprocess.run(base + ["file", "recv", remote, local],
                                   capture_output=True, timeout=timeout,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if os.path.isfile(local) and os.path.getsize(local) > 1000:
                        with open(local, "rb") as f:
                            data = f.read()
                        # 校验 JPEG 结尾（EOI 标记），确保没读到半截
                        if data[:2] == b"\xff\xd8" and data.rstrip().endswith(b"\xff\xd9"):
                            return data
                except Exception:
                    pass
                time.sleep(0.15)
            return None
        try:
            r = subprocess.run(base + a, capture_output=True, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                return None
            return r.stdout if binary else r.stdout.decode("utf-8", "ignore")
        except Exception:
            return None
    # ADB 通道
    if not ADB_EXE or not os.path.isfile(ADB_EXE):
        return None
    try:
        r = subprocess.run(
            [ADB_EXE] + list(args), capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return r.stdout if binary else r.stdout.decode("utf-8", "ignore")


# 兼容旧调用名
run_adb = run_device


class ScreenWorker(QThread):
    frame = Signal(object)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = True

    def stop(self):
        self.running = False

    def run(self):
        global latest_frame_id, latest_size
        import io
        from PIL import Image
        while self.running:
            data = run_adb(["exec-out", "screencap", "-p"], binary=True, timeout=12)
            if data:
                try:
                    im = Image.open(io.BytesIO(data)).convert("RGB")
                    w, h = im.size
                    qimg = QImage(im.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
                    with frame_lock:
                        latest_frame_id += 1
                        latest_size = (w, h)
                    self.frame.emit(qimg)
                except Exception:
                    self.error.emit("截图解码失败")
            else:
                self.error.emit("截图失败：请检查设备连接或屏幕是否点亮")
            for _ in range(14):
                if not self.running:
                    break
                time.sleep(0.1)


class BootstrapWorker(QThread):
    """后台从 exe 尾部解压运行环境，避免窗口启动卡住。"""
    done = Signal(bool, str)          # (是否成功, 说明)
    progress = Signal(int, int, int)  # (百分比, 当前文件序号, 文件总数)

    def run(self):
        try:
            def on_progress(pct, idx, total):
                self.progress.emit(pct, idx, total)
            ok = _extract_embedded_runtime(progress=on_progress)
            if ok and probe_runtime():
                self.done.emit(True, "运行环境安装完成")
            else:
                self.done.emit(False, "运行环境解压失败或内容不完整")
        except Exception as e:
            self.done.emit(False, f"运行环境解压异常：{e}")


class AutoWorker(QThread):
    click = Signal(str)
    log = Signal(str)
    error = Signal(str)
    page_warn = Signal(str)    # 参数为空=解除提示，否则为提示文字

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = True
        self.proc = None

    def stop(self):
        self.running = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass

    def run(self):
        global CHILD_PY, CHILD_SCRIPT
        if not CHILD_PY or not os.path.isfile(CHILD_PY):
            self.error.emit("找不到内置 Python 运行环境")
            return
        env = os.environ.copy()
        if ADB_EXE and os.path.isfile(ADB_EXE):
            env["PATH"] = os.path.dirname(ADB_EXE) + os.pathsep + env.get("PATH", "")
        # 内置运行库的 DLL 放在 python.exe 同级，PATH 前置确保新电脑也能找到
        env["PATH"] = os.path.dirname(CHILD_PY) + os.pathsep + env.get("PATH", "")
        if CHILD_PYTHONPATH:
            env["PYTHONPATH"] = CHILD_PYTHONPATH
        env["PYTHONIOENCODING"] = "utf-8"
        # 把检测到的设备通道告知子进程（HDC 时 adb 不可用）
        env["QSHUI_CHANNEL"] = DEVICE_CHANNEL
        if DEVICE_CHANNEL == "hdc" and HDC_EXE:
            env["QSHUI_HDC_EXE"] = HDC_EXE
            env["QSHUI_HDC_TARGET"] = HDC_TARGET
        # 显式注入 site-packages，不依赖外部 PYTHONPATH（新电脑/虚拟机更稳）
        bootstrap = (
            "import sys,runpy;"
            f"sys.path.insert(0,{json.dumps(CHILD_PYTHONPATH or '')});"
            f"runpy.run_path({json.dumps(CHILD_SCRIPT)},run_name='__main__')"
        )
        try:
            self.proc = subprocess.Popen(
                [CHILD_PY, "-u", "-c", bootstrap],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            self.error.emit(f"启动自动化失败：{e}")
            return

        self.log.emit("自动化已启动（独立运行环境）")
        pat = re.compile(r"点击 #\d+\s+\[[^\]]+\]\s+(\S+)\s+<-")
        try:
            for line in self.proc.stdout:
                if not self.running:
                    break
                line = line.rstrip()
                if not line:
                    continue
                m = pat.search(line)
                if m:
                    self.click.emit(m.group(1))
                if line.startswith("@@PAGE_WARN@@"):
                    self.page_warn.emit(line[len("@@PAGE_WARN@@"):])
                elif line.startswith("@@PAGE_OK@@"):
                    self.page_warn.emit("")
                self.log.emit(line)
        except Exception as e:
            self.error.emit(f"读取日志失败：{e}")
        finally:
            if self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
        self.log.emit("自动化已停止")


class EnvCheckWorker(QThread):
    """在后台做环境检测，避免阻塞 GUI 主线程导致启动白屏。"""
    done = Signal(dict)

    def run(self):
        global ADB_EXE
        res = {
            "python_ok": False, "python_text": "", "ocr_ok": False, "ocr_text": "",
            "adb_ok": False, "adb_text": "", "adb_found": False,
            "device_ok": False, "device_text": "", "device_label": "",
            "device_model": "", "hint": "", "channel": "adb",
        }
        # Python / OCR：新起一个进程 import 重型库，耗时最长，放到后台
        if CHILD_PY and os.path.isfile(CHILD_PY):
            try:
                check_env = os.environ.copy()
                # 内置 DLL 优先从 python.exe 同级目录加载
                check_env["PATH"] = os.path.dirname(CHILD_PY) + os.pathsep + check_env.get("PATH", "")
                if CHILD_PYTHONPATH:
                    check_env["PYTHONPATH"] = CHILD_PYTHONPATH
                check_code = (
                    "import sys;"
                    f"sys.path.insert(0,{json.dumps(CHILD_PYTHONPATH or '')});"
                    "import cv2,numpy,rapidocr_onnxruntime;"
                    "print(sys.version.split()[0])"
                )
                r = subprocess.run(
                    [CHILD_PY, "-c", check_code],
                    capture_output=True, text=True, timeout=25, env=check_env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                # 详细诊断写文件，便于在新电脑/虚拟机定位问题
                diag = (
                    f"python={CHILD_PY}\nsite-packages={CHILD_PYTHONPATH}\n"
                    f"returncode={r.returncode}\n--- stdout ---\n{r.stdout}\n"
                    f"--- stderr ---\n{r.stderr}\n"
                )
                try:
                    with open(os.path.join(APPDATA_DIR, "env_check.log"), "w", encoding="utf-8") as f:
                        f.write(diag)
                except Exception:
                    pass
                if r.returncode == 0:
                    ver = r.stdout.strip().splitlines()[-1]
                    res["python_ok"] = True
                    res["python_text"] = f"Python 运行环境：内置 {ver}"
                    res["ocr_ok"] = True
                    res["ocr_text"] = "OCR 识别组件：RapidOCR 就绪"
                else:
                    lines = [x.strip() for x in (r.stderr or r.stdout or "").splitlines() if x.strip()]
                    detail = lines[-1][:70] if lines else f"退出码 {r.returncode}"
                    res["python_text"] = "Python 运行环境：依赖不完整"
                    res["ocr_text"] = f"OCR 识别组件：缺失 {detail}"
                    res["hint"] = "依赖详情已写入 env_check.log（位于 %APPDATA%\\QishuiHelper）。"
            except Exception as e:
                res["python_text"] = f"Python 运行环境：检测失败 ({e})"
                res["ocr_text"] = "OCR 识别组件：检测失败"
                res["hint"] = f"检测异常：{e}"
        else:
            res["python_text"] = "Python 运行环境：未找到"
            res["ocr_text"] = "OCR 识别组件：未找到"
            res["hint"] = "未找到内置运行环境，请确认 exe 完整，或重新解压后再试。"

        # 设备通道检测：优先 ADB（安卓/兼容机型），无设备则回退 HDC（HarmonyOS NEXT）
        global DEVICE_CHANNEL, HDC_EXE, HDC_TARGET
        DEVICE_CHANNEL = "adb"
        adb = find_adb()
        adb_has_device = False
        if adb and os.path.isfile(adb):
            ADB_EXE = adb
            res["adb_found"] = True
            out = run_device(["version"], timeout=8) or ""
            ver = out.splitlines()[1] if len(out.splitlines()) > 1 else out.strip()
            res["adb_ok"] = True
            res["adb_text"] = f"ADB 调试工具：{os.path.basename(adb)}  {ver}"
            out = run_device(["devices"], timeout=8) or ""
            lines = [l.strip() for l in out.splitlines() if l.strip()]
            device_line = next((l for l in lines if not l.startswith("List of") and "\tdevice" in l), None)
            auth_line = next((l for l in lines if "unauthorized" in l), None)
            adb_has_device = bool(device_line)
            if device_line:
                serial = device_line.split()[0]
                props = run_device(["shell", "getprop"], timeout=10) or ""

                def gp(key):
                    m = re.search(r"\[" + re.escape(key) + r"\]\s*:\s*\[([^\]]*)\]", props)
                    return m.group(1).strip() if m else ""

                model = gp("ro.product.model")
                market = gp("ro.config.marketing_name") or gp("ro.product.marketname")
                wm = (run_device(["shell", "wm", "size"], timeout=8) or "").strip()
                shown = market or model or serial
                res["channel"] = "adb"
                res["device_ok"] = True
                res["device_model"] = shown
                res["device_text"] = f"设备连接：{shown} 已就绪"
                res["device_label"] = f"设备：{shown}  |  {serial}  |  {wm}"
            elif auth_line:
                res["device_text"] = "设备连接：ADB 未授权"
        else:
            res["adb_text"] = "ADB 调试工具：未找到"

        # ADB 侧没有授权设备 → 尝试 HDC（鸿蒙 NEXT）
        if not adb_has_device:
            hx, target = find_hdc()
            if hx and target:
                HDC_EXE, HDC_TARGET = hx, target
                DEVICE_CHANNEL = "hdc"
                res["channel"] = "hdc"
                hv = ""
                try:
                    vr = subprocess.run([hx, "-v"], capture_output=True, timeout=8,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    hv = vr.stdout.decode("utf-8", "ignore").strip().splitlines()[0]
                except Exception:
                    pass
                res["adb_ok"] = True
                res["adb_found"] = True   # 通道已就绪，避免误弹“选择 adb.exe”对话框
                res["adb_text"] = f"调试工具：HDC {os.path.basename(hx)}  {hv}"
                # 鸿蒙机型：const.product.name 为市场名，const.product.model 为型号代码
                name = (run_device(["shell", "param", "get", "const.product.name"], timeout=8) or "").strip()
                model = (run_device(["shell", "param", "get", "const.product.model"], timeout=8) or "").strip()
                shown = name or model or target
                res["device_ok"] = True
                res["device_model"] = shown
                res["device_text"] = f"设备连接：{shown} 已就绪（HarmonyOS）"
                res["device_label"] = f"设备：{shown}  |  {target}  |  HDC"
                res["hint"] = ""
            elif not res["device_ok"]:
                res["device_text"] = "设备连接：未发现设备"
                res["hint"] = "请插好数据线并开启 USB 调试；鸿蒙 NEXT 需开启 HDC 调试，然后点“重新检测”。"
        self.done.emit(res)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("汽水广告助手")
        if os.path.isfile(ICON_PATH):
            self.setWindowIcon(QIcon(ICON_PATH))
        self.setWindowFlags(Qt.Window | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint)
        self.resize(1120, 780)
        self.cfg = load_config()
        self.total_ads = int(self.cfg.get("total_ads", 0))
        self.session_ads = 0
        self.clicks = 0
        self.screen_worker = None
        self.auto_worker = None
        self.env_worker = None
        self.running = False
        self._log_queue = queue.Queue()
        self.bootstrap_worker = None
        self._last_qimg = None

        self.init_ui()
        self.apply_style()

        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.update_clock)
        self.clock_timer.start(1000)
        self.update_clock()

        self.log_timer = QTimer(self)
        self.log_timer.timeout.connect(self.flush_log)
        self.log_timer.start(150)

        global CHILD_PY, CHILD_SCRIPT, CHILD_PYTHONPATH
        if RUNTIME_READY:
            QTimer.singleShot(300, self.check_environment)
        else:
            # 环境未就绪：先显示提示，后台解压，完成后再检测
            self.on_page_warn("首次运行正在安装运行环境，请稍候（约需十几秒）…")
            self.append_log(RUNTIME_EXTRACT_MSG or "首次运行：正在准备运行环境…")
            if getattr(sys, "frozen", False):
                self.bootstrap_worker = BootstrapWorker(self)
                self.bootstrap_worker.done.connect(self.on_bootstrap_done)
                self.bootstrap_worker.progress.connect(self.on_bootstrap_progress)
                self.progress_bar.show()
                self.bootstrap_worker.start()
            else:
                QTimer.singleShot(300, self.check_environment)

    # ---------- UI ----------
    def init_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(14)

        # 顶栏
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        t = QLabel("汽水广告助手")
        t.setObjectName("title")
        sub = QLabel("Harmony / Android UI 自动化 · 实时画面监控")
        sub.setObjectName("subtitle")
        title_box.addWidget(t)
        title_box.addWidget(sub)
        header.addLayout(title_box)
        header.addSpacing(18)
        model_box = QVBoxLayout()
        model_cap = QLabel("当前设备")
        model_cap.setObjectName("modelCap")
        self.model_label = QLabel("未连接")
        self.model_label.setObjectName("modelValue")
        model_box.addWidget(model_cap)
        model_box.addWidget(self.model_label)
        header.addLayout(model_box)
        header.addStretch(1)
        self.date_label = QLabel("")
        self.date_label.setObjectName("date")
        self.date_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.date_label)
        outer.addLayout(header)

        # 主体
        body = QHBoxLayout()
        body.setSpacing(14)

        # 左：实时画面
        left = QFrame()
        left.setObjectName("card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(14, 14, 14, 14)
        lv.setSpacing(10)
        lb_title = QLabel("设备实时画面")
        lb_title.setObjectName("cardTitle")
        lv.addWidget(lb_title)
        # 画面容器：实时画面 + 覆盖 its 上的页面提示条
        screen_box = QWidget()
        screen_box.setObjectName("screenBox")
        sb = QVBoxLayout(screen_box)
        sb.setContentsMargins(0, 0, 0, 0)
        self.screen_label = QLabel("正在连接设备…")
        self.screen_label.setObjectName("screen")
        self.screen_label.setAlignment(Qt.AlignCenter)
        self.screen_label.setMinimumSize(360, 640)
        self.screen_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        sb.addWidget(self.screen_label)
        self.page_hint = QLabel("")
        self.page_hint.setObjectName("pageHint")
        self.page_hint.setAlignment(Qt.AlignCenter)
        self.page_hint.setWordWrap(True)
        self.page_hint.hide()
        sb.addWidget(self.page_hint)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("extractProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("正在安装运行环境 %p%")
        self.progress_bar.hide()
        sb.addWidget(self.progress_bar)
        lv.addWidget(screen_box, 1)
        self.device_label = QLabel("设备：未检测")
        self.device_label.setObjectName("muted")
        lv.addWidget(self.device_label)
        body.addWidget(left, 2)

        # 右：统计 + 环境 + 控制
        right = QFrame()
        right.setObjectName("card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(14, 14, 14, 14)
        rv.setSpacing(12)

        stat_title = QLabel("运行概览")
        stat_title.setObjectName("cardTitle")
        rv.addWidget(stat_title)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.session_card = self.make_stat("本次已看", "0", "accent")
        self.total_card = self.make_stat("累计已看", str(self.total_ads), "blue")
        self.click_card = self.make_stat("总点击", "0", "purple")
        grid.addWidget(self.session_card, 0, 0)
        grid.addWidget(self.total_card, 0, 1)
        grid.addWidget(self.click_card, 1, 0, 1, 2)
        rv.addLayout(grid)

        env_title = QLabel("环境检测")
        env_title.setObjectName("cardTitle")
        rv.addWidget(env_title)
        self.env_labels = {}
        for key, text in [("python", "Python 运行环境"), ("ocr", "OCR 识别组件"),
                          ("adb", "调试工具"), ("device", "设备连接")]:
            lab = QLabel(f"○  {text}：检测中…")
            lab.setObjectName("env")
            self.env_labels[key] = lab
            rv.addWidget(lab)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hint")
        self.hint_label.setWordWrap(True)
        rv.addWidget(self.hint_label)

        rv.addStretch(1)

        btn_row = QHBoxLayout()
        self.start_btn = QPushButton("开始")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.toggle_start)
        self.recheck_btn = QPushButton("重新检测")
        self.recheck_btn.clicked.connect(self.check_environment)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(self.stop_all)
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.recheck_btn)
        btn_row.addWidget(self.stop_btn)
        rv.addLayout(btn_row)
        body.addWidget(right, 1)
        outer.addLayout(body, 1)

        # 日志
        log_frame = QFrame()
        log_frame.setObjectName("card")
        lf = QVBoxLayout(log_frame)
        lf.setContentsMargins(12, 10, 12, 10)
        lt = QLabel("运行日志")
        lt.setObjectName("cardTitle")
        lf.addWidget(lt)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(130)
        self.log_view.setObjectName("log")
        lf.addWidget(self.log_view)
        outer.addWidget(log_frame)

    def make_stat(self, name, value, color):
        f = QFrame()
        f.setObjectName("stat")
        f.setProperty("color", color)
        v = QVBoxLayout(f)
        v.setContentsMargins(14, 10, 14, 10)
        n = QLabel(name)
        n.setObjectName("statName")
        num = QLabel(value)
        num.setObjectName("statValue" + color.capitalize())
        v.addWidget(n)
        v.addWidget(num)
        f.value_label = num
        return f

    def apply_style(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background:#0b1220; color:#e6edf7;
                font-family:'Microsoft YaHei','Segoe UI',sans-serif; font-size:13px; }
            QLabel#title { font-size:24px; font-weight:700; color:#f8fafc; }
            QLabel#subtitle { font-size:12px; color:#7c8ba5; }
            QLabel#date { font-size:13px; color:#93c5fd; font-weight:600; }
            QLabel#modelCap { font-size:11px; color:#7c8ba5; }
            QLabel#modelValue { font-size:15px; color:#34d399; font-weight:700;
                padding:3px 10px; background:#0e1829; border:1px solid #24513f;
                border-radius:8px; }
            QFrame#card { background:#111c30; border:1px solid #1e2d47; border-radius:14px; }
            QLabel#cardTitle { font-size:14px; font-weight:700; color:#cbd5e1; }
            QLabel#muted { color:#7c8ba5; font-size:12px; }
            QLabel#screen { background:#070d18; border:1px solid #22304a; border-radius:10px;
                color:#64748b; font-size:13px; }
            QLabel#env { color:#cbd5e1; padding:5px 8px; background:#0e1829;
                border:1px solid #1c2b43; border-radius:8px; }
            QLabel#hint { color:#fbbf24; font-size:12px; }
            QWidget#screenBox { background:transparent; }
            QLabel#pageHint { color:#1a1200; font-size:13px; font-weight:700;
                background:#fbbf24; border-radius:8px; padding:12px 14px; margin:8px; }
            QProgressBar#extractProgress { background:#0e1829; border:1px solid #24513f;
                border-radius:8px; height:26px; color:#d1fae5; font-size:12px;
                font-weight:600; text-align:center; margin:8px; }
            QProgressBar#extractProgress::chunk { background:#10b981; border-radius:7px; }
            QFrame#stat { background:#16243b; border:1px solid #243752; border-radius:12px; }
            QLabel#statName { color:#8ea3c0; font-size:12px; }
            QLabel#statValueAccent { color:#34d399; font-size:32px; font-weight:700; }
            QLabel#statValueBlue { color:#60a5fa; font-size:32px; font-weight:700; }
            QLabel#statValuePurple { color:#c084fc; font-size:26px; font-weight:700; }
            QPushButton { background:#1b2b45; color:#dbe7f7; border:1px solid #2a3d5c;
                border-radius:9px; padding:9px 16px; font-weight:600; }
            QPushButton:hover { background:#23375a; }
            QPushButton#primary { background:#10b981; color:#052e24; border:none; }
            QPushButton#primary:hover { background:#34d399; }
            QPlainTextEdit#log { background:#0a1424; color:#9fb3cc; border:1px solid #1e2d47;
                border-radius:8px; font-family:Consolas,'Microsoft YaHei'; font-size:12px; }
        """)

    # ---------- 逻辑 ----------
    def update_clock(self):
        now = datetime.now()
        weeks = "一二三四五六日"[now.weekday()]
        self.date_label.setText(f"{now:%Y年%m月%d日}  星期{weeks}  {now:%H:%M:%S}")

    def append_log(self, text):
        self._log_queue.put(text)

    def flush_log(self):
        while not self._log_queue.empty():
            text = self._log_queue.get()
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_view.appendPlainText(f"[{ts}] {text}")

    def set_env(self, key, ok, text):
        lab = self.env_labels[key]
        mark = "●" if ok else "○"
        lab.setText(f"{mark}  {text}")
        lab.setStyleSheet(
            "QLabel#env { color:#6ee7b7; padding:5px 8px; background:#0e1829;"
            "border:1px solid #24513f; border-radius:8px; }" if ok else
            "QLabel#env { color:#fda4af; padding:5px 8px; background:#0e1829;"
            "border:1px solid #52303a; border-radius:8px; }"
        )

    def check_environment(self):
        """后台检测环境，主线程立即返回，避免启动白屏。"""
        if self.env_worker and self.env_worker.isRunning():
            return
        self.append_log("开始检测运行环境…")
        self.env_worker = EnvCheckWorker(self)
        self.env_worker.done.connect(self.on_env_result)
        self.env_worker.start()

    def on_env_result(self, res):
        """环境检测结果回到主线程后再更新界面。"""
        global ADB_EXE
        self.set_env("python", res["python_ok"], res["python_text"])
        self.set_env("ocr", res["ocr_ok"], res["ocr_text"])
        self.set_env("adb", res["adb_ok"], res["adb_text"])

        if not res["adb_found"]:
            path, _ = QFileDialog.getOpenFileName(self, "选择 adb.exe", "", "adb.exe (adb.exe)")
            if path:
                cfg = load_config()
                cfg["adb_path"] = path
                save_config(cfg)
                self.check_environment()
            return

        if res["device_ok"]:
            self.device_label.setText(res["device_label"])
            self.model_label.setText(res["device_model"])
            self.set_env("device", True, res["device_text"])
            self.hint_label.setText("")
            self.on_page_warn("")
            ch_name = "HDC（HarmonyOS NEXT）" if res.get("channel") == "hdc" else "ADB"
            self.append_log(f"环境检测完成：{ch_name} 通道，设备已就绪")
            if "--dry-run" not in sys.argv:
                self.start_all()
            else:
                self.append_log("测试模式：只检测环境，不启动自动点击")
        else:
            self.model_label.setText("未连接")
            self.set_env("device", False, res["device_text"])
            self.hint_label.setText(res["hint"])
            self.on_page_warn("未检测到设备，无法检测广告页面。请插好数据线，并打开汽水音乐「看广告领会员」页面。")

    def start_all(self):
        if self.screen_worker is None or not self.screen_worker.isRunning():
            self.screen_worker = ScreenWorker(self)
            self.screen_worker.frame.connect(self.on_frame)
            self.screen_worker.error.connect(lambda m: self.append_log(m))
            self.screen_worker.start()
        if self.auto_worker is None or not self.auto_worker.isRunning():
            self.auto_worker = AutoWorker(self)
            self.auto_worker.click.connect(self.on_click)
            self.auto_worker.log.connect(self.append_log)
            self.auto_worker.page_warn.connect(self.on_page_warn)
            self.auto_worker.error.connect(lambda m: (self.append_log(m), self.set_env("device", False, m)))
            self.auto_worker.start()
        self.running = True
        self.start_btn.setText("暂停")
        self.append_log("已开始自动运行")

    def pause(self):
        if self.auto_worker and self.auto_worker.isRunning():
            self.auto_worker.stop()
            self.auto_worker.wait(3000)
        self.running = False
        self.start_btn.setText("继续")
        self.append_log("已暂停（画面仍实时刷新）")

    def toggle_start(self):
        if self.running:
            self.pause()
        else:
            self.start_all()

    def stop_all(self):
        if self.auto_worker and self.auto_worker.isRunning():
            self.auto_worker.stop()
            self.auto_worker.wait(3000)
        if self.screen_worker and self.screen_worker.isRunning():
            self.screen_worker.stop()
            self.screen_worker.wait(3000)
        self.running = False
        self.start_btn.setText("开始")
        self.screen_label.setText("已停止")
        self.append_log("已停止，累计数据已保存")

    def on_frame(self, qimg):
        # 缓存最新帧，窗口缩放时可立即重新适配
        self._last_qimg = qimg
        self._refresh_preview()

    def _refresh_preview(self):
        """按预览区实际宽高等比缩放，保证完整画面可见、不被裁切或拉伸。"""
        qimg = getattr(self, "_last_qimg", None)
        if qimg is None:
            return
        w, h = qimg.width(), qimg.height()
        if w == 0 or h == 0:
            return
        # 同时受宽、高约束：竖屏画面不会因窗口变宽而被撑满裁掉底部
        tw = max(self.screen_label.width() - 6, 100)
        th = max(self.screen_label.height() - 6, 100)
        pix = QPixmap.fromImage(qimg).scaled(
            tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.screen_label.setPixmap(pix)

    def resizeEvent(self, event):
        """窗口缩放时立即按新尺寸重新适配预览画面。"""
        super().resizeEvent(event)
        self._refresh_preview()

    def on_bootstrap_progress(self, pct, idx, total):
        """后台解压进度更新（_worker 线程信号，已在 GUI 线程执行）。"""
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(f"正在安装运行环境 {pct}%  ({idx}/{total} 个文件)")

    def on_bootstrap_done(self, ok, msg):
        """后台解压环境完成：刷新运行时路径并继续环境检测。"""
        global CHILD_PY, CHILD_SCRIPT, CHILD_PYTHONPATH
        self.progress_bar.hide()
        self.append_log(msg)
        if ok:
            CHILD_PY, CHILD_SCRIPT, CHILD_PYTHONPATH = find_child_runtime()
            self.on_page_warn("")
            self.check_environment()
        else:
            self.on_page_warn("运行环境安装失败：" + msg + "。请把 exe 放在有写入权限的目录后重启，或联系开发者。")

    def on_page_warn(self, text):
        """脚本检测到（未）在看广告页面时显示/隐藏画面提示条。"""
        if text:
            self.page_hint.setText("⚠️  " + text)
            self.page_hint.show()
        else:
            self.page_hint.clear()
            self.page_hint.hide()

    def on_click(self, target):
        self.clicks += 1
        self.click_card.value_label.setText(str(self.clicks))
        if target in ("领取成功", "退出不看了"):
            self.session_ads += 1
            self.total_ads += 1
            self.session_card.value_label.setText(str(self.session_ads))
            self.total_card.value_label.setText(str(self.total_ads))
            cfg = load_config()
            cfg["total_ads"] = self.total_ads
            save_config(cfg)
        self.append_log(f"点击：{target}")

    def closeEvent(self, event):
        try:
            if self.bootstrap_worker and self.bootstrap_worker.isRunning():
                self.bootstrap_worker.wait(3000)
            if self.env_worker and self.env_worker.isRunning():
                self.env_worker.wait(2000)
            if self.auto_worker and self.auto_worker.isRunning():
                self.auto_worker.stop()
                self.auto_worker.wait(2000)
            if self.screen_worker and self.screen_worker.isRunning():
                self.screen_worker.stop()
                self.screen_worker.wait(2000)
        except Exception:
            pass
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("汽水广告助手")
    if os.path.isfile(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))
    w = MainWindow()
    w.show()
    QTimer.singleShot(0, lambda: set_dark_titlebar(w.winId()))
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

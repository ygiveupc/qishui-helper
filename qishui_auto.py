# -*- coding: utf-8 -*-
# QSH_RUNTIME_V7
"""
汽水音乐自动看广告（纯 UI 自动化）

通道：
  主通道 —— adb exec-out screencap + RapidOCR（视频广告是持续渲染的 SurfaceView，
            uiautomator 等不到 idle，实测必然失败，所以 OCR 才是主通道）
  可选   —— adb shell uiautomator dump（部分设备/静态页可用，启动时自动探测，
            连续失败会自动关闭）
  附加   —— input keyevent 164 静音（退出恢复）

声明：只点击界面上真实存在的按钮，不修改 App、不伪造广告观看进度、不加速播放。
      广告该播多久还是多久，本脚本只负责替你点“领取奖励 / 继续观看 / 跳过”。
"""
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime

# Windows 控制台默认 GBK，强制 UTF-8 避免中文 print 报错
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ================== 配置区 ==================
# 领奖目标（按优先级，先点靠前的）
# 补充直播间互动广告的常见文案变体，避免遇到「继续互动」时无目标可点而卡住
REWARD_TARGETS = ["领取奖励", "继续观看", "继续互动", "领取金币福利", "开心收下"]
# 关闭类目标：广告结束页右上角的「领取成功 ×」胶囊，点它才会关掉广告、弹出奖励弹窗
CLOSE_TARGETS = ["领取成功", "退出不看了"]
# 「xx秒后 / xx s 后进入直播间 [取消]」：文字需同时含倒计时和「进入直播间」，
# 避免把普通横幅「点击进入直播间」也当成自动跳转

# 跳过目标（仅当广告本身允许跳过时才会出现）
SKIP_TARGETS = ["跳过广告", "跳过", "关闭广告"]
ENABLE_SKIP = True          # 提前点“跳过”有可能拿不到奖励，视情况关掉

USE_UIAUTOMATOR = False     # True / False / "auto"。默认关：它看不到弹窗等覆盖层，会抢占 OCR
OCR_SCORE = 0.5             # OCR 置信度下限
FUZZY = True                # 允许轻微识别误差
POLL_INTERVAL = 0.1         # 每轮间隔（截图+OCR 本身约 0.8~1.5s）
OCR_FALLBACK_INTERVAL = 2.5 # 保留：uiautomator 兜底时的最小间隔
CLICK_COOLDOWN = 0.4        # 点击后冷却；同坐标重复点击由 do_click 的 3s 去重兜底
MUTE_ON_START = False       # 默认不动音量；需要广告期间静音再改成 True
OCR_MAX_WIDTH = 720         # OCR 缩放宽度（太小会漏「取消」等小字，别低于 600）
SAVE_CLICK_DEBUG = True     # 命中时保存标注截图
# 页面状态检测：看广告/领会员流程的特征词；长时间看不到且无点击则提示去打开页面
PAGE_FEATURES = ["领取奖励", "继续观看", "领取成功", "退出不看了", "免费听", "今日免费听",
                 "看视频", "看广告", "领会员", "得会员", "再看一个", "跳过广告"]
PAGE_MIN_HITS = 2           # 至少命中 2 个特征词才算在广告页，避免主页「会员」等宽泛词误判
PAGE_GRACE = 20             # 连续多少秒无页面特征、无点击后提示（秒）
DUMP_PATH = "/sdcard/qishui_dump.xml"
UIA_TIMEOUT = 4             # uiautomator 单次超时；失败会浪费这么久，所以探测后就别频繁试
UIA_MAX_FAIL = 3            # 连续失败几次后自动关闭 uiautomator

# 各目标允许点击的区域（相对屏幕宽高 0~1）
TARGET_ROI = {
    "领取奖励": {"x": (0.20, 0.80), "y": (0.30, 0.78)},
    "继续观看": {"x": (0.20, 0.80), "y": (0.30, 0.78)},
    "领取成功": {"x": (0.55, 1.00), "y": (0.00, 0.20)},
    "退出不看了": {"x": (0.00, 1.00), "y": (0.80, 1.00)},
    "跳过广告": {"x": (0.55, 1.00), "y": (0.00, 0.20)},
    "跳过":     {"x": (0.55, 1.00), "y": (0.00, 0.20)},
    "关闭广告": {"x": (0.55, 1.00), "y": (0.00, 0.20)},
}
CENTER_TARGETS = {"领取奖励", "继续观看", "继续互动", "领取金币福利", "开心收下"}
# ===========================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEBUG_DIR = os.path.join(SCRIPT_DIR, "debug_clicks")

click_seq = 0
ocr_engine = None
last_ocr_ts = 0.0
screen_cache = None
muted = False
saved_volume = None
uia_ok = None
uia_fails = 0
last_click = {"target": None, "x": -1, "y": -1, "ts": 0.0}

# 输入注入方式： Xiaomi HyperOS 等 ROM 会拦截 input tap（INJECT_EVENTS 权限），
# 此时自动降级到 monkey 脚本注入。None=未探测, "input"=标准, "monkey"=降级。
INPUT_MODE = None
MONKEY_SCRIPT = "/data/local/tmp/qsh_tap.monkey"


# ------------------------- 设备通道基础（ADB / HDC 自动识别） -------------------------
# GUI 通过环境变量注入具体工具路径与目标设备；独立运行时自动探测。
CHANNEL = "adb"              # "adb" 或 "hdc"
HDC_BIN = ""                 # hdc.exe 路径
HDC_TARGET = ""              # hdc 目标序列号
HDC_REMOTE_SNAP = "/data/local/tmp/qsh_snap.jpeg"


def _find_hdc():
    """返回 (hdc.exe, 首个USB目标)；否则 None。只查固定路径，不递归扫描。"""
    cands = []
    cfg = os.environ.get("HDC_EXE", "")
    if cfg:
        cands.append(cfg)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(base_dir, "hdc.exe"))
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
        try:
            r = subprocess.run([exe, "list", "targets", "-v"], capture_output=True,
                               timeout=6,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = r.stdout.decode("utf-8", "ignore")
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 3 and parts[1] == "USB" and parts[2] == "Connected":
                    return exe, parts[0]
        except Exception:
            continue
    return None


def detect_channel():
    """优先 ADB（已授权设备），没有则回退 HDC。返回通道名。"""
    global CHANNEL, HDC_BIN, HDC_TARGET
    # 环境变量强制指定（GUI 检测后注入）
    forced = os.environ.get("QSHUI_CHANNEL", "").lower()
    if forced in ("adb", "hdc"):
        CHANNEL = forced
        HDC_BIN = os.environ.get("QSHUI_HDC_EXE", HDC_BIN)
        HDC_TARGET = os.environ.get("QSHUI_HDC_TARGET", HDC_TARGET)
        return CHANNEL
    # 自动探测
    try:
        r = subprocess.run(["adb", "devices"], capture_output=True, timeout=8,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = [l for l in r.stdout.decode("utf-8", "ignore").splitlines()
                 if "\tdevice" in l]
        if lines:
            CHANNEL = "adb"
            return CHANNEL
    except Exception:
        pass
    hdc = _find_hdc()
    if hdc:
        HDC_BIN, HDC_TARGET = hdc
        CHANNEL = "hdc"
        return CHANNEL
    CHANNEL = "adb"
    return CHANNEL


def adb(args, binary=False, timeout=20):
    """执行命令，失败/超时返回 None。args 为 adb 风格参数，HDC 下自动转换。"""
    if CHANNEL == "hdc":
        return _hdc(args, binary=binary, timeout=timeout)
    try:
        r = subprocess.run(["adb"] + args, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            return None
        return r.stdout if binary else r.stdout.decode("utf-8", "ignore")
    except Exception:
        return None


def _adb_raw(args, timeout=20, input_data=None):
    """直接执行 adb 命令，返回 (returncode, stdout, stderr)，不做通道转换。
    input_data: 通过 stdin 传给 adb（写脚本文件必须用它，否则写入空文件）。"""
    try:
        r = subprocess.run(["adb"] + args, input=input_data, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return -1, b"", str(e).encode("utf-8", "ignore")


def _monkey_tap(x, y):
    """用 monkey 脚本注入点击，绕过 HyperOS 对 input tap 的 INJECT_EVENTS 限制。"""
    script = (
        "type= raw events\n"
        "count= 2\n"
        "speed= 1.0\n"
        "start data >>\n"
        f"DispatchPointer(0,0,0,{x},{y},1,1,0,1,1,0,0)\n"
        "UserWait(120)\n"
        f"DispatchPointer(0,0,1,{x},{y},1,1,0,1,1,0,0)\n"
    )
    data = script.encode("utf-8")
    # 关键：必须通过 stdin 把内容传给 cat，否则写入 0 字节空文件导致点击无效
    rc, _, _ = _adb_raw(["shell", f"cat > {MONKEY_SCRIPT}"], timeout=5, input_data=data)
    # 写回校验：读回内容必须包含 DispatchPointer，否则用 base64 兜底
    _, verify, _ = _adb_raw(["shell", "cat", MONKEY_SCRIPT], timeout=5)
    if b"DispatchPointer" not in (verify or b""):
        import base64
        b64 = base64.b64encode(data).decode("ascii")
        _adb_raw(["shell", f"echo {b64} | base64 -d > {MONKEY_SCRIPT}"], timeout=5)
        _, verify, _ = _adb_raw(["shell", "cat", MONKEY_SCRIPT], timeout=5)
    if b"DispatchPointer" not in (verify or b""):
        return False
    rc, out, err = _adb_raw(["shell", "monkey", "-f", MONKEY_SCRIPT, "1"], timeout=15)
    combined = out + err
    return rc == 0 and b"Events injected" in combined and b"Events injected: 0" not in combined


def tap(x, y):
    """点击屏幕：优先 input tap，遇到 INJECT_EVENTS 权限错误自动降级到 monkey。"""
    global INPUT_MODE
    if CHANNEL == "hdc":
        return adb(["shell", "input", "tap", str(x), str(y)]) is not None
    if INPUT_MODE == "monkey":
        return _monkey_tap(x, y)
    rc, out, err = _adb_raw(["shell", "input", "tap", str(x), str(y)])
    if rc == 0:
        INPUT_MODE = "input"
        return True
    combined = (out + err).decode("utf-8", "ignore")
    if "INJECT_EVENTS" in combined or "SecurityException" in combined:
        print("  · 检测到 input tap 被系统拦截，切换为兼容点击模式（monkey）")
        INPUT_MODE = "monkey"
        return _monkey_tap(x, y)
    return False


def _hdc(args, binary=False, timeout=20):
    """把 adb 风格命令映射为 hdc 命令。"""
    global HDC_BIN, HDC_TARGET
    if not HDC_BIN or not os.path.isfile(HDC_BIN):
        if not HDC_TARGET:
            found = _find_hdc()
            if not found:
                return None
            HDC_BIN, HDC_TARGET = found
    base = [HDC_BIN]
    if HDC_TARGET:
        base += ["-t", HDC_TARGET]
    a = list(args)

    # 点击：adb shell input tap x y  ->  hdc shell uinput -T -c x y
    if a[:3] == ["shell", "input", "tap"] and len(a) >= 5:
        a = ["shell", "uinput", "-T", "-c", a[3], a[4]]
    # 音量键事件：鸿蒙键码不同，静音默认关闭，这里仅做兼容映射
    elif a[:3] == ["shell", "input", "keyevent"] and len(a) >= 4:
        a = ["shell", "uinput", "-K", "-d", a[3]]
    # uiautomator 在鸿蒙不可用，直接判失败（OCR 仍是主通道）
    elif len(a) >= 2 and a[0] == "shell" and "uiautomator" in a:
        return None
    # 分辨率：鸿蒙无 wm，返回空由截图尺寸兜底
    elif a[:2] == ["shell", "wm"]:
        return ""

    # 截图落盘：snapshot_display 只接受 .jpeg，写到设备临时目录（带短重试+完整性校验）
    if a[:3] == ["exec-out", "screencap", "-p"] or (binary and a[:2] == ["exec-out", "screencap"]):
        import tempfile
        local = os.path.join(tempfile.gettempdir(), "qshui_hdc_snap.jpeg")
        for _attempt in range(2):
            try:
                if os.path.exists(local):
                    os.remove(local)
                snap = subprocess.run(base + ["shell", "snapshot_display", "-f", HDC_REMOTE_SNAP],
                                      capture_output=True, timeout=timeout,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if snap.returncode != 0:
                    time.sleep(0.15)
                    continue
                subprocess.run(base + ["file", "recv", HDC_REMOTE_SNAP, local],
                               capture_output=True, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if os.path.isfile(local) and os.path.getsize(local) > 1000:
                    with open(local, "rb") as f:
                        data = f.read()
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


def screen_size():
    """返回逻辑分辨率 (宽, 高)。鸿蒙无 wm，由截图尺寸兜底。"""
    global screen_cache
    if screen_cache:
        return screen_cache
    out = adb(["shell", "wm", "size"]) or ""
    ms = re.findall(r"(\d+)x(\d+)", out)
    screen_cache = (int(ms[-1][0]), int(ms[-1][1])) if ms else (1080, 2400)
    return screen_cache


def set_screen_size(w, h):
    global screen_cache
    if w and h:
        screen_cache = (int(w), int(h))


# ------------------------- 文字匹配 -------------------------
def normalize_text(s):
    if not s:
        return ""
    s = s.strip().replace(" ", "").replace("\u3000", "")
    s = re.sub(r"[×xX✕✖·•\|丨\[\]【】()（）\d:：，,。.]+$", "", s)
    s = re.sub(r"^[×xX✕✖·•\|丨]+", "", s)
    s = s.replace("领収", "领取").replace("领职", "领取").replace("领敢", "领取")
    s = s.replace("奨", "奖").replace("奬", "奖").replace("勵", "励")
    return s


def text_match(recognized, target):
    a = normalize_text(recognized)
    b = normalize_text(target)
    if not a:
        return False
    if a == b or b in a:
        return True
    # 识别结果比目标短时，只允许 3 字以上的子串（避免“广告”误配“关闭广告”）
    if len(a) >= 3 and a in b:
        return True
    if not FUZZY:
        return False
    hit = sum(1 for ch in b if ch in a)
    return hit >= max(2, len(b) - 1)


def in_roi(cx, cy, sw, sh, target):
    roi = TARGET_ROI.get(target, {"x": (0.0, 1.0), "y": (0.0, 1.0)})
    (x0, x1), (y0, y1) = roi["x"], roi["y"]
    return x0 * sw <= cx <= x1 * sw and y0 * sh <= cy <= y1 * sh


# ------------------------- 通道一：OCR（主） -------------------------
def ocr_available():
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
        from rapidocr_onnxruntime import RapidOCR  # noqa: F401
        return True
    except Exception:
        return False


def get_ocr():
    global ocr_engine
    if ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        ocr_engine = RapidOCR()
    return ocr_engine


def screenshot():
    import cv2
    import numpy as np
    data = adb(["exec-out", "screencap", "-p"], binary=True, timeout=10)
    if not data:
        return None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is not None:
        h, w = img.shape[:2]
        set_screen_size(w, h)  # 以真实截图为准，避免 wm size 分辨率不一致
    return img


def ocr_nodes(screen):
    """返回 [(label, cx, cy), ...]，坐标为原图像素"""
    import cv2
    import numpy as np
    h, w = screen.shape[:2]
    scale = 1.0
    img = screen
    if w > OCR_MAX_WIDTH:
        scale = OCR_MAX_WIDTH / float(w)
        img = cv2.resize(screen, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    result, _ = get_ocr()(img, use_cls=False)
    if not result:
        return []
    inv = 1.0 / scale
    items = []
    for row in result:
        if not row or len(row) < 3:
            continue
        box, text, score = row[0], row[1], float(row[2])
        if score < OCR_SCORE:
            continue
        pts = np.array(box, dtype=np.float32)
        cx = float(pts[:, 0].mean()) * inv
        cy = float(pts[:, 1].mean()) * inv
        x1 = int(round(float(pts[:, 0].min()) * inv))
        x2 = int(round(float(pts[:, 0].max()) * inv))
        y1 = int(round(float(pts[:, 1].min()) * inv))
        y2 = int(round(float(pts[:, 1].max()) * inv))
        items.append((str(text), int(round(cx)), int(round(cy)), x1, y1, x2, y2))
    return items


# ------------------------- 通道二：uiautomator（可选） -------------------------
def dump_nodes(timeout=20):
    """返回 [(label, cx, cy), ...]；失败返回 None"""
    adb(["shell", "rm", "-f", DUMP_PATH], timeout=timeout)
    adb(["shell", "uiautomator", "dump", "--compressed", DUMP_PATH], timeout=timeout)
    xml = adb(["shell", "cat", DUMP_PATH], timeout=timeout)
    if not xml or "<hierarchy" not in xml:
        return None
    xml = xml[xml.find("<hierarchy"):]
    end = xml.rfind(">")
    if end > 0:
        xml = xml[: end + 1]
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None

    nodes = []
    for n in root.iter("node"):
        label = (n.get("text") or "").strip() or (n.get("content-desc") or "").strip()
        if not label:
            continue
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds") or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        nodes.append((label, (x1 + x2) // 2, (y1 + y2) // 2, x1, y1, x2, y2))
    return nodes


def uia_available():
    """启动探测一次；失败则本次会话关闭。"""
    global uia_ok
    if uia_ok is not None:
        return uia_ok
    if USE_UIAUTOMATOR is False:
        uia_ok = False
    elif USE_UIAUTOMATOR is True:
        uia_ok = True
    else:
        print("· 探测 uiautomator …")
        t = time.time()
        uia_ok = dump_nodes(timeout=UIA_TIMEOUT) is not None
        print(f"  {'✅ 可用' if uia_ok else '❌ 不可用（等不到 idle），改用 OCR'}"
              f"（{time.time() - t:.1f}s）")
    return uia_ok


# ------------------------- 点击 -------------------------
def save_debug(screen, x, y, target, label):
    if not SAVE_CLICK_DEBUG or screen is None:
        return
    try:
        import cv2
        os.makedirs(DEBUG_DIR, exist_ok=True)
        vis = screen.copy()
        cv2.drawMarker(vis, (x, y), (0, 0, 255), cv2.MARKER_CROSS, 60, 3)
        cv2.circle(vis, (x, y), 28, (0, 0, 255), 3)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = re.sub(r"[^\w\u4e00-\u9fff]+", "_", target)
        cv2.imwrite(os.path.join(DEBUG_DIR, f"{ts}_{click_seq:04d}_{safe}_{x}_{y}.png"), vis)
    except Exception:
        pass


def do_click(x, y, target, label, source, screen=None):
    """点击并抑制 3 秒内同一坐标的重复点击"""
    global click_seq
    now = time.time()
    if (target == last_click["target"]
            and abs(x - last_click["x"]) < 20
            and abs(y - last_click["y"]) < 20
            and now - last_click["ts"] < 3.0):
        return False

    click_seq += 1
    last_click.update(target=target, x=x, y=y, ts=now)
    print(f"  >>> 点击 #{click_seq} [{datetime.now():%H:%M:%S}] "
          f"{target} <- 「{label}」 @({x},{y}) via {source}")
    tap(x, y)
    save_debug(screen, x, y, target, label)
    return True


# 「xx秒后 / xx s 后进入直播间 [取消]」：数字 + 秒/s/S + 后，且同段含「进入直播间」
LIVE_ENTER_RE = re.compile(r"\d+\s*[秒sSｓＳ]\s*后")


def try_cancel_live_enter(nodes, source):
    """检测到「4s后进入直播间」这类倒计时时，点「取消」拦下来，避免被自动带进直播间。"""
    if not nodes:
        return False

    def is_countdown(lbl):
        return bool(LIVE_ENTER_RE.search(lbl)) and ("进入直播间" in lbl)

    if not any(is_countdown(n[0]) for n in nodes):
        return False

    # 优先找独立的「取消」节点
    for n in nodes:
        if normalize_text(n[0]) == "取消":
            print(f"  >>> 拦截「进入直播间」，点取消 <- 「{n[0]}」 @({n[1]},{n[2]})")
            do_click(n[1], n[2], "取消", n[0], source)
            return True

    # 兜底：OCR 把「倒计时 + 取消」并成一段时，点该段右侧（取消在右边）
    for n in nodes:
        lbl = normalize_text(n[0])
        if "取消" in lbl and len(lbl) <= 12:
            x1, x2 = n[3], n[5]
            tx = int(x2 - (x2 - x1) * 0.12)
            print(f"  >>> 拦截「进入直播间」，点取消(合并段右侧) <- 「{n[0]}」 @({tx},{n[2]})")
            do_click(tx, n[2], "取消", n[0], source)
            return True

    return False


# -------- 已进入直播间时自动退出 --------
# 只用直播间「独有」强特征；「购物车/关注主播」在电商广告里也会出现，会误判，已移除
LIVE_MARKERS = ["欢迎来到直播间", "说点什么", "更多直播", "关注主播", "送礼物", "直播间"]
# 出现这些广告核心按钮时，一定是在广告页，绝不当直播间处理（防止误判）
ADPAGE_MARKERS = ["继续观看", "领取奖励", "领取成功", "继续解锁", "再看", "坚持退出",
                  "退出不看了", "看视频", "领会员", "秒后可领取", "秒继续",
                  "继续互动", "领取金币福利", "开心收下", "完成互动"]
_live_last_exit = 0.0


def is_live_room(nodes):
    """用直播间独有文字判断是否已经进入直播间（强特征独立成段命中）。"""
    if not nodes:
        return False
    labels = [normalize_text(n[0]) for n in nodes if normalize_text(n[0])]
    # 白名单优先：有广告按钮就绝不是直播间
    for m in ADPAGE_MARKERS:
        mm = normalize_text(m)
        if any(mm in lbl or lbl in mm for lbl in labels if len(lbl) >= 2):
            return False
    for marker in LIVE_MARKERS:
        m = normalize_text(marker)
        for lbl in labels:
            # 必须强特征单独成段或短标签才命中，避免长句里夹带「购物车」之类误判
            if lbl == m or (len(lbl) <= len(m) + 2 and m in lbl) or (len(m) <= 6 and m in lbl and len(lbl) <= 12):
                return True
    return False


def _find_node(nodes, *keywords, contains=True):
    """找标签命中任一关键词的第一个节点，返回 (label,cx,cy) 或 None。"""
    for n in nodes:
        lbl = normalize_text(n[0])
        if not lbl:
            continue
        for kw in keywords:
            k = normalize_text(kw)
            if (k in lbl) if contains else (lbl == k):
                return (n[0], n[1], n[2])
    return None


def try_exit_live_room(nodes, source, screen=None):
    """已经进了直播间：两步退出（点× → 挽留弹窗点「退出不看了」），回到广告页。"""
    global _live_last_exit
    if not nodes:
        return False

    # 第 2 步：点 × 后弹出「为你精选以下直播」挽留页，必须点「退出不看了」才真正退出。
    # 这一步要在 is_live_room 判断之前处理：此时背景仍是直播间文字，会被判为直播间。
    if _find_node(nodes, "为你精选以下直播", "退出不看了", "浏览更多直播"):
        quit_node = _find_node(nodes, "退出不看了")
        now = time.time()
        if now - _live_last_exit < 2:
            return True
        _live_last_exit = now
        if quit_node:
            print(f"  >>> 直播间挽留弹窗，点「退出不看了」 <- 「{quit_node[0]}」 @({quit_node[1]},{quit_node[2]})")
            do_click(quit_node[1], quit_node[2], "退出不看了", quit_node[0], source, screen)
        else:
            sw, sh = screen_size()
            x, y = int(sw * 0.5), int(sh * 0.955)
            print(f"  >>> 直播间挽留弹窗，点「退出不看了」(固定位) @({x},{y})")
            do_click(x, y, "退出不看了", "退出不看了", source, screen)
        return True

    # 优惠券弹窗（「恭喜您获得一张惊喜券 / 开心收下」）会挡住 ×，先点掉
    coupon = _find_node(nodes, "开心收下", "恭喜您获得", "恭喜你获得")
    if coupon and is_live_room(nodes):
        now = time.time()
        if now - _live_last_exit < 2:
            return True
        _live_last_exit = now
        print(f"  >>> 直播间优惠券弹窗，先点掉 <- 「{coupon[0]}」 @({coupon[1]},{coupon[2]})")
        do_click(coupon[1], coupon[2], "关闭优惠券", coupon[0], source, screen)
        return True

    if not is_live_room(nodes):
        return False
    now = time.time()
    if now - _live_last_exit < 5:   # 5 秒内不重复点，避免卡在直播间死循环
        return True
    sw, sh = screen_size()
    # 右上角 × 关闭按钮；优先用识别到的 ×/X 节点，没有就用固定位置
    for n in nodes:
        lbl = normalize_text(n[0])
        if lbl in ("×", "X", "x", "✕", "✖", "关闭"):
            if n[1] > sw * 0.85 and n[2] < sh * 0.15 and n[2] > sh * 0.06:  # 排除状态栏图标
                _live_last_exit = now
                print(f"  >>> 检测到直播间，点右上角×退出 <- 「{n[0]}」 @({n[1]},{n[2]})")
                do_click(n[1], n[2], "退出直播间", n[0], source, screen)
                return True
    # 直播间关闭 × 在「观看人数」右侧一行（约 y=190），不在手机状态栏（y≈88）。
    x, y = int(sw * 0.945), int(sh * 0.079)
    _live_last_exit = now
    print(f"  >>> 检测到直播间，点右上角×退出(固定位) @({x},{y})")
    do_click(x, y, "退出直播间", "×", source, screen)
    return True


def match_and_click(nodes, source, screen=None):
    """在节点里找目标并点击。命中返回目标字符串，否则 None"""
    if not nodes:
        return None
    # 已进入直播间：先退出，回到广告流程
    if try_exit_live_room(nodes, source, screen):
        return "退出直播间"
    # 「xx秒后进入直播间 [取消]」优先拦下，别被带进直播间
    if try_cancel_live_enter(nodes, source):
        return "取消"
    sw, sh = screen_size()
    # 领奖优先，其次“领取成功 / 退出不看了”（关广告），最后才跳过
    targets = REWARD_TARGETS + CLOSE_TARGETS + (SKIP_TARGETS if ENABLE_SKIP else [])

    for target in targets:
        cands = []
        for node in nodes:
            label, cx, cy = node[0], node[1], node[2]
            if not text_match(label, target):
                continue
            if not in_roi(cx, cy, sw, sh, target):
                continue
            cands.append(node)
        if not cands:
            continue

        if target in CENTER_TARGETS:
            midx, midy = sw * 0.5, sh * 0.5
            cands.sort(key=lambda c: (c[1] - midx) ** 2 + (c[2] - midy) ** 2)
        else:
            cands.sort(key=lambda c: (-c[1], c[2]))  # 偏右上

        label, cx, cy = cands[0][0], cands[0][1], cands[0][2]
        # 「领取成功 ×」是同一个胶囊按钮，整个都能点，直接点中心最稳
        do_click(cx, cy, target, label, source, screen)
        return target

    return None


# ------------------------- 静音 -------------------------
def get_music_volume():
    """返回媒体音量索引；失败 None"""
    out = adb(["shell", "cmd", "media_session", "volume", "--stream", "3", "--get"]) or ""
    m = re.search(r"volume is (\d+)", out)
    return int(m.group(1)) if m else None


def toggle_mute():
    # KEYCODE_VOLUME_MUTE：在“原音量”和 0 之间切换
    adb(["shell", "input", "keyevent", "164"])


def mute_on_start():
    global muted, saved_volume
    if not MUTE_ON_START:
        return
    v = get_music_volume()
    if v is None:
        print("⚠️  读不到媒体音量，跳过自动静音（不影响点击）")
        return
    if v == 0:
        print("🔇 当前已是静音，跳过")
        return
    saved_volume = v
    toggle_mute()
    time.sleep(0.3)
    if get_music_volume() == 0:
        muted = True
        print(f"🔇 已静音（原音量 {v}，退出时恢复）")
    else:
        print("⚠️  静音未生效，继续运行")


def unmute():
    global muted
    if not muted:
        return
    # 只有当前确实是 0 才切回，避免把用户自己调过的音量又打开
    if get_music_volume() == 0:
        toggle_mute()
    muted = False
    print("🔊 已恢复音量")


# ------------------------- 主循环 -------------------------
def main():
    global last_ocr_ts, uia_fails

    ch = detect_channel()
    use_ocr = ocr_available()
    use_uia = uia_available() if CHANNEL == "adb" else False  # 鸿蒙无 uiautomator
    sw, sh = screen_size()

    print("🚀 汽水音乐自动看广告脚本启动")
    print(f"   设备通道: {'ADB（安卓/兼容机型）' if ch == 'adb' else 'HDC（HarmonyOS NEXT）'}")
    print(f"   逻辑分辨率: {sw}x{sh}")
    print(f"   主通道: {'OCR' if use_ocr else '（OCR 不可用）'}   "
          f"uiautomator: {'开' if use_uia else '关'}")
    print(f"   领奖目标: {REWARD_TARGETS}")
    print(f"   跳过目标: {SKIP_TARGETS if ENABLE_SKIP else '已禁用'}")
    print("   停止请按 Ctrl + C")
    print("-" * 50)

    if not use_ocr and not use_uia:
        print("❌ 没有可用通道：请 pip install -r requirements.txt")
        return

    mute_on_start()
    idle = 0
    page_warned = False
    last_activity_ts = time.time()   # 最近一次看到页面特征或发生点击的时刻
    try:
        while True:
            clicked = False
            all_nodes = []

            # 主通道：OCR。奖励弹窗等覆盖层 uiautomator 抓不到，必须靠 OCR
            if use_ocr:
                screen = screenshot()
                if screen is not None:
                    all_nodes = ocr_nodes(screen)
                    if match_and_click(all_nodes, "ocr", screen):
                        clicked = True

            # 兜底：OCR 没找到时才用 uiautomator
            if not clicked and use_uia:
                nodes = dump_nodes(timeout=UIA_TIMEOUT)
                if nodes is None:
                    uia_fails += 1
                    if uia_fails >= UIA_MAX_FAIL:
                        print(f"⚠️  uiautomator 连续失败 {uia_fails} 次，本次会话关闭")
                        use_uia = False
                else:
                    uia_fails = 0
                    all_nodes += nodes
                    if match_and_click(nodes, "uia"):
                        clicked = True

            # ---- 页面状态检测：长时间既无点击、也看不到广告页特征 → 提示用户去打开页面 ----
            now = time.time()
            feature_hits = sum(1 for n in all_nodes if any(f in (n[0] or "") for f in PAGE_FEATURES))
            has_feature = feature_hits >= PAGE_MIN_HITS
            if clicked or has_feature:
                last_activity_ts = now
                if page_warned:
                    print("@@PAGE_OK@@已检测到看广告页面，提示解除")
                    page_warned = False
            elif not page_warned and (now - last_activity_ts) >= PAGE_GRACE:
                print("@@PAGE_WARN@@未检测到汽水音乐看广告页面，请先打开汽水音乐并进入「看广告领会员」页面")
                page_warned = True

            if clicked:
                idle = 0
                time.sleep(CLICK_COOLDOWN)
                continue

            idle += 1
            if idle % 10 == 0:
                print(f"· 等待中…（{idle} 轮，未发现可点按钮）")
            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        unmute()


if __name__ == "__main__":
    main()

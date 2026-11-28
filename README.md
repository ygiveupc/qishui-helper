# 汽水广告助手

Windows 桌面工具 + 纯 UI 自动化脚本，用于自动完成汽水音乐「看广告领奖励」流程中的点击操作（领取奖励 / 继续观看 / 跳过 / 退出直播间等）。

## 行为声明

脚本**只点击界面上真实存在的按钮**，不修改 App、不伪造广告观看进度、不加速播放。广告该播多久仍然播多久，脚本只负责在按钮出现时替你点击。

## 功能

- **GUI（qishui_gui.py）**：实时投屏、日期、本次/累计已看广告数、总点击数、运行环境与设备检测、日志。首次运行自解压内置 Python 运行环境（带进度条），之后按版本标记跳过。
- **自动化脚本（qishui_auto.py）**：
  - 主通道：`adb exec-out screencap` + RapidOCR 识别按钮文字（视频广告是持续渲染的 SurfaceView，`uiautomator` 等不到 idle，因此 OCR 为主）。
  - 辅助通道：`adb shell uiautomator dump`（静态页可用时自动探测，连续失败自动关闭）。
  - 支持 HarmonyOS NEXT（HDC），自动识别 ADB / HDC 通道。
  - 自动处理直播间误入、挽留弹窗、优惠券弹窗、倒计时自动跳转等页面。

## 环境要求

- Windows 10/11
- Python 3.10+（源码运行 GUI 时）
- Android SDK platform-tools（adb）并确保 `adb` 在 PATH 中；或 HarmonyOS 的 `hdc`
- 手机开启 USB 调试，通过 USB 连接电脑

OCR 相关可选依赖：

```bash
pip install -r requirements.txt
```

不装也能跑：主通道 OCR 依赖 `opencv-python` / `numpy` / `rapidocr-onnxruntime`，装不上（如 Python 3.14 暂无对应轮子）可忽略。

## 使用

### 方式一：源码运行自动化脚本

```bash
python qishui_auto.py
```

或双击 `启动.bat`（优先用同目录 `.venv`，否则用系统 `python`）。

### 方式二：源码运行 GUI

```bash
pip install PyQt5
python qishui_gui.py
```

### 方式三：打包成 exe

```bash
# 安装 PyInstaller 与 GUI 依赖
pip install pyinstaller PyQt5

# 可选：设置 ADB_PATH / HDC_PATH 把设备工具打进 exe
set ADB_PATH=C:\path\to\adb.exe
pyinstaller --clean --noconfirm 汽水广告助手.spec

# 构建精简运行环境（可选，用于首次运行自解压）
python build_slim.py <已有运行环境目录>
python attach_payload.py dist\汽水广告助手.exe
```

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `qishui_gui.py` | GUI 主程序，含首次解压进度条 |
| `qishui_auto.py` | 自动化核心脚本（可单独运行） |
| `汽水广告助手.spec` | PyInstaller 打包配置 |
| `build_slim.py` | 从已有环境构建精简 runtime |
| `attach_payload.py` | 把 runtime 压缩附加到 exe 尾部 |
| `make_icon.py` | 生成 app_icon.ico（依赖 Pillow） |
| `requirements.txt` | OCR 可选依赖 |
| `启动.bat` | 源码一键启动脚本 |

## 免责声明

本项目仅供个人学习与自动化操作研究使用。请遵守所在平台的服务条款及相关法律法规；因使用本项目导致的账号风险或其他后果，由使用者自行承担。

# 运行手册

## 准备环境

需要 macOS 14 或更新版本、Xcode 命令行工具、Python 3.10 或更新版本、NumPy 和 FFmpeg。在 Skill 根目录下运行以下命令。Python 环境、音效和浮漂特征默认放在 `~/Library/Application Support/wow-fishing/`，可用 `WOW_FISHING_DATA_DIR` 指定其他音效和特征目录。

```sh
scripts="$PWD/scripts"
runtime="$HOME/Library/Application Support/wow-fishing"
python3 -m venv "$runtime/venv"
. "$runtime/venv/bin/activate"
python -m pip install numpy
python "$scripts/autofish.py" --probe
```

在 macOS「隐私与安全性」中给启动脚本的应用授权屏幕录制。实钓还需要辅助功能里的输入权限，可运行 `python "$scripts/autofish.py" --request-access` 后按系统提示操作。调整权限后按系统提示重启启动端。

在游戏中开启音效，将钓鱼技能放在普通动作条并绑定 `1`，开启自动拾取，并确认 `K` 能打开和关闭专业面板。目标模式适配钓鱼位于次要专业中间位置的中文客户端布局。取景时让浮漂出现在游戏窗口中央水面区域，避免大幅转动镜头。游戏窗口至少为 640×360。

## 从本机提取上钩音效

首次运行时用 CMake 和 [CascLib](https://github.com/ladislav-zezula/CascLib) 构建动态库，再从游戏安装目录导出四个音效。若安装目录不同，传入实际路径。CascLib 与运行导出脚本的 Python 必须用同一处理器架构。

```sh
runtime="$HOME/Library/Application Support/wow-fishing"
git clone https://github.com/ladislav-zezula/CascLib.git "$runtime/CascLib"
cmake -S "$runtime/CascLib" -B "$runtime/casc-build" \
  -DCMAKE_OSX_ARCHITECTURES="$(python -c 'import platform; print(platform.machine())')" \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DCMAKE_BUILD_TYPE=Release -DCASC_BUILD_SHARED_LIB=ON -DCASC_BUILD_STATIC_LIB=OFF
cmake --build "$runtime/casc-build" --config Release
python "$scripts/export_sounds.py" "$runtime/casc-build/casc.framework/casc" \
  --game "/Applications/World of Warcraft"
```

如果构建产物是 `libcasc.dylib`，将其路径传给导出脚本。脚本按游戏文件 ID 查找音效并校验内容。

## 校准浮漂

```sh
python "$scripts/calibrate_bobber.py" --delay 8
```

看到提示后切到游戏，手动抛竿，把鼠标停在浮漂主体中央直到采集结束。可在不同位置重复两三次。模板保存在数据目录的 `examples/bobber-features.npy`，最多保留最近六次。镜头距离、游戏 UI 缩放或画面质量改变后，如识别不稳定，重新校准并试跑一杆。

## 管理会话

| 用途 | 命令 |
| --- | --- |
| 手动钓鱼时震动提示 | `python "$scripts/listen.py" --minutes 10` |
| 回放自己的录音，检查音效命中 | `python "$scripts/autofish.py" --replay /path/to/bite.wav` |
| 单杆实测 | `python "$scripts/autofish.py" --input mouse --casts 1` |
| 监控至目标技能 | `python "$scripts/autofish.py" --input mouse --skill-target 150` |
| 停止当前会话 | 前台按 Ctrl+C，后台对本会话主进程执行 `kill -INT <PID>` |

震动提醒需要已连接并支持握把震动的 Xbox 手柄。回放模式的输入为 mock，录音可用 WAV 或 16 kHz 单声道 float32 PCM，测试录音要在上钩声前保留至少一秒。实钓只在魔兽处于前台时发送输入。目标模式切出游戏会暂停，切回后继续，音频中断时尝试重连。鼠标按当前目标显示器的刷新率分步移动，上限 125 Hz，取不到刷新率时用 60 Hz。

目标模式开跑前和之后每 10 杆短暂打开一次专业面板，以两次一致的 OCR 结果确认技能，下一次读到技能达到目标时停止。涨点可能出现在两次检查之间。日志出现 `Fishing skill cap ... is below target` 时，先在游戏里提升技能上限。出现 `Could not confirm the fishing skill` 时，核对专业面板的位置、布局及按键绑定。出现 `Heard a bite, but could not localize one bobber` 时，调整取景或标定后再跑一杆。

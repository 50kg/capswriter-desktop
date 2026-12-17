# 开发与构建

## 组成

这是基于 CapsWriter-Offline v2.6 的 Windows 桌面增强层，而不是独立重新训练的语音模型。`overlay/` 只保存有修改的客户端文件与公开默认配置；安装时覆盖到经过 SHA-256 校验的官方运行包。识别服务的模型代码继续来自上游。

`tools/VoiceStatus.cs` 提供唯一托盘与非激活状态胶囊；`VoiceSettings.cs` 提供统一设置；`InputTargetProbe.cs` 通过 Windows UI Automation 只读获取输入目标证据。Python 输出层负责确认输入并在必要时只复制完整结果。

`hold_gate.py` 为独立单键统一提供 0.3 秒判定。Windows 按键钩子将事件交给顺序工作队列，避免在钩子内等待录音锁。唯一在钩子内直接模拟按键的地方是 Alt 说话键的松开：此时把物理松开替换为“空键 0xE8 + 模拟松开”，让窗口看不到单独的 Alt 按下再松开，从而不激活菜单；模拟失败时放行原始松开。

锁屏、UAC 和 Ctrl+Alt+Del 会在按键松开前切到安全桌面，钩子收不到松开事件。`hold_gate.py` 在每次按下时用系统按键状态剔除这类残留键；`shortcut_manager.py` 每秒检查输入桌面，确认离开过并返回后重置按键状态、重装键盘和鼠标监听。

## 只维护一套代码：源码目录即运行目录

仓库根目录可以直接作为日常运行目录（`scripts\Install.ps1` 不带 `-InstallDirectory` 时就地安装）。此时 `CapsWriter\`、`部署记录\`、`临时文件\`、`验证\`、个人设置和编译出的 exe 都已被 `.gitignore` 排除，录音、日志和热词不会进入提交。

同一份客户端代码会出现在两处：仓库跟踪的 `overlay\core\` 和实际运行的 `CapsWriter\CapsWriter-Offline\core\`。`tools\sync-overlay.ps1` 在每次启动（`start.ps1`）和重启输入端（`restart-client.ps1`）前把两边对齐：内容不同的文件，以修改时间较新的一份覆盖另一份，并记入 `部署记录\overlay-sync.log`。因此改哪一边都可以，改完从托盘“重启输入端”即可生效，随后 `git status` 看到的就是这次改动。

`config_client.py`、`config_server.py` 不参与对齐：`overlay\` 里是公开默认值，运行环境里是个人设置。`tools\`、`scripts\`、`tests\`、`docs\` 只有一份，直接修改。

日常流程：修改 → 托盘重启输入端 → `python -X utf8 -m unittest discover -s tests` → 提交并推送。

## 构建

Windows 10/11 x64 和 .NET Framework 4.x 即可编译桌面组件：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Build.ps1
```

输出三个程序到 `tools/`，均不进入 Git。开发测试使用 Python 3.12+ 标准库；日常客户端使用官方包内的 Python 3.13 环境，无需让用户另外配置 Python 依赖。

```powershell
python -X utf8 -m unittest discover -s tests -v
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Check.ps1
```

CI 在 Windows 上构建 UI、执行单元测试并解析 PowerShell 脚本，不下载大模型，也不宣称完成真实麦克风或第三方输入框测试。

## 安装器验证

准备 `manifest.json` 指定的两个官方压缩包，运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install.ps1 -InstallDirectory "E:\capswriter-clean-test" -ArchiveDirectory "E:\official-archives"
```

安装器不会自动启动识别服务。使用独立安装目录，避免与日常实例争用全局互斥或 6016 端口。再次安装应保留现有设置、热词和高级配置。

## 发布包

先提交经过检查的源码，再运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Package.ps1
```

这条命令生成轻量包：使用 `git archive HEAD` 中的已提交内容，并加入从当前源码构建的三个桌面组件，生成 ZIP 和 SHA-256 文件。

要生成解压即用的完整离线包，先准备 `manifest.json` 对应的两个官方原始压缩包：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Package-Offline.ps1 -ArchiveDirectory "E:\official-archives"
```

完整包的构建工具需要开发机上的 Python 3.12+；终端用户不需要 Python 或安装步骤。构建器重新校验官方包摘要，将原始运行环境、模型、已提交覆盖层、公开默认配置和许可文件合并到一个 ZIP，不复制个人运行目录。上游模型实验脚本、在线角色配置、缓存、日志和录音目录不纳入完整包。打包逻辑有小型合成 ZIP 的自动测试，CI 不下载大模型。

首次启动会创建日志和临时目录，并在不存在设备缓存时自动枚举本机麦克风。请在不影响日常实例的独立目录中测试完整包；使用不同本机端口测试后，不要把测试配置重新打包。

## 本地功能验证范围

初版桌面功能已验证：单实例托盘、麦克风切换保存、实时收音检查、左 Alt / 左 Ctrl 独立启动、0.3 秒长按、组合键取消、录音提示显示/隐藏、官方 60/4 分段配置，以及正常输入、无输入位置、只读目标、拒绝粘贴与完整结果剪贴板兜底。

这些结果来自 Windows 上的专用输入测试窗口和实际录音流程，不代表所有应用、音频接口或硬件均兼容。没有把开发机器的录音或识别内容作为公开测试数据。

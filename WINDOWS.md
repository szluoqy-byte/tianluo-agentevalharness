# Windows 使用与验证

在 Windows 上也从 Agent Runtime 的会话调用 Skill。Python、运行态和项目使用同一套文件系统路径。使用 WSL 时，三者都放在 WSL 中。

## 在会话里试用

- **试对话**　「用 tianluo-eval-run 临时试跑 demo-eval/tasks/owner-001，给我实际问答和评分。」需要宿主能独立分派和续接会话。
- **保存证据**　「用 tianluo-eval-run 跑一次 demo-eval，执行和评分并发都为 1，保存 Job，完成后用 tianluo-eval-analysis 给我报告。」
- **复查**　「用 tianluo-eval-analysis 分析刚才的 Job，列出评分异常和证据缺口，不重评。」

按需选择一种运行方式，避免重复调用。完整 Job 使用宿主已配置的模型，可能计费。PowerShell 相关命令供开发和排查问题使用。

## 1. 离线自检

在源码仓库根目录打开 PowerShell 7 或 Windows PowerShell 5.1，使用 Python 3.11+。若没有 `py` 启动器，确认 `python --version` 后将 `py -3` 改为 `python`。以下设置只影响当前会话。

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
py -3 -X utf8 --version
$env:TL_OPENCODE_INTEGRATION = '0'
$env:TL_CLAUDE_INTEGRATION = '0'
$env:TL_LARGE_TESTS = '0'
py -3 -X utf8 -B -m unittest discover -s tests
```

默认测试使用临时文件、模拟 CLI、本地 HTTP 和进程，不调用外部模型。未启用的集成用例会显示 `skipped`。原生 Windows 额外检查目录联接和文件锁。真实 CLI 验证见[宿主编排与 Job](tests/README.md#宿主编排与-job)。

## 2. 运行态与编码

- **宿主检测**　从仓库根目录执行 `py -3 -X utf8 .\skills\tianluo-eval-run\scripts\run.py adapters` 可检查识别条件，追加适配器 ID 查看配置说明。查询不连接宿主。核对 Job 中 `manifest.json` 的 `runtime_type`。
- **中文输入**　PowerShell 5.1 通过管道传递中文可能损坏内容。批量创建时优先用 `--input` 传文件，支持 UTF-8、带 BOM 的 UTF-8 或 UTF-16。示例见[资产协议](skills/tianluo-eval-design/references/asset-protocol.md)。
- **环境脚本**　优先使用 `.py`。`.ps1` 优先使用 `pwsh`，其次为 `powershell.exe`，遵循系统执行策略。兼容 5.1 的中文脚本保存为带 BOM 的 UTF-8。`.sh` 用 LF，准备 Git for Windows 的 Bash。
- **评分脚本**　保留入口严格拼写为 `judge.py`。Run 用当前 Python 直接执行，路径含空格时也会把上下文路径作为单个参数传入。脚本使用本机账号权限。

## 3. 恢复与查证

- 建议用短路径工作区，例如 `D:\tl`。遇到 `WinError 206` 时检查[长路径设置](https://docs.python.org/3/using/windows.html#removing-the-max-path-limitation)。恢复在途 Job 时保留原工作目录，避免同步工具或编辑器独占正在更新的文件。
- Job 可由宿主后台托管。遇到 `RECOVERY_REQUIRED`，先查 `blocked` 和试次回执，核实后再让 Run 恢复。详见[运行手册](skills/tianluo-eval-run/references/usage.md)。
- 核对 `target/conversation.json` 的中文、评分回执和报告证据链接。脚本评分查试次下的 `judge.json`，Judge 评分查原生 Skill 调用回执。跨盘无法生成相对链接时，报告显示 Job 内路径。用目录权限保护 `jobs`，分享前确认原始会话、日志与文件不含私密内容。

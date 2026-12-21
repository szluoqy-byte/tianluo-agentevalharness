# Windows 使用与验证

以下命令在原生 Windows 的 PowerShell 7 或 Windows PowerShell 5.1 中执行。从仓库根目录开始。Python、运行态和项目使用同一套文件系统路径。使用 WSL 时，把三者都放在 WSL 环境中，按 [README](README.md) 的 Linux 示例操作。

## 1. 离线自检

安装 Python 3.11 或更新版本即可。若使用虚拟环境或没有 `py` 启动器，先用 `python --version` 确认版本，再将下文的 `py -3` 换成 `python`。以下设置只影响当前 PowerShell 会话。

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
py -3 -X utf8 --version
$env:TL_OPENCODE_INTEGRATION = '0'
$env:TL_CLAUDE_INTEGRATION = '0'
$env:TL_LARGE_TESTS = '0'
py -3 -X utf8 -B -m unittest discover -s tests
```

看到 `OK` 表示所选测试通过。未启用的 CLI 集成用例会显示 `skipped`。本步使用临时文件、模拟 CLI、本机 HTTP 服务和本机进程，不调用模型。Windows 下会额外检查目录联接。

## 2. 安装到已有项目

按运行态选择一组命令。把示例路径换成已有项目或专用工作区路径，路径可含中文和空格。

**OpenCode**

```powershell
$Project = 'D:\项目\天罗 验收'
$Installer = '.\examples\install_opencode.py'
$Skills = Join-Path $Project '.opencode\skills'
py -3 -X utf8 $Installer --project $Project
py -3 -X utf8 $Installer --project $Project --check
```

**Claude Code**

```powershell
$Project = 'D:\项目\天罗 验收'
$Installer = '.\examples\install_claude.py'
$Skills = Join-Path $Project '.claude\skills'
py -3 -X utf8 $Installer --project $Project
py -3 -X utf8 $Installer --project $Project --check
```

**CodeAgentCLI**

```powershell
$Project = 'D:\项目\天罗 验收'
$Installer = '.\examples\install_codeagent.py'
$Skills = Join-Path $Project '.cac\skills'
py -3 -X utf8 $Installer --project $Project
py -3 -X utf8 $Installer --project $Project --check
```

**GDEClaw**

```powershell
$env:GDECLAW_HOME = 'D:\评测专用\GDEClaw'
$Project = Join-Path $env:GDECLAW_HOME 'workspaces\default'
$Installer = '.\examples\install_gdeclaw.py'
$Skills = Join-Path $Project 'skills'
py -3 -X utf8 $Installer --project $Project
py -3 -X utf8 $Installer --project $Project --check
```

检查结果应有四行“一致”。若有本地差异，核对后等旧 Job 结束，再从仓库根目录执行 `py -3 -X utf8 $Installer --project $Project --update`。更新会把旧版移到对应平台的 `tianluo-backups` 目录，详见[更新与回退](README.md#已有安装与更新)。

## 3. 离线创建和审查一条任务

沿用上一步的 `$Project` 和 `$Skills`。生成器要求 `demo-eval` 尚不存在。这里用临时 JSON 文件传入中文，避开旧版 PowerShell 对外部程序管道的默认编码。

```powershell
Set-Location -LiteralPath $Project
$Dataset = Join-Path $Project 'demo-eval'
$Run = Join-Path $Skills 'tianluo-eval-run\scripts\run.py'
$Analysis = Join-Path $Skills 'tianluo-eval-analysis\scripts\analyze.py'
$Cases = New-TemporaryFile
try {
    $Json = @'
[
  {
    "task_id": "owner-001",
    "instruction": "请向我核实这张工单的负责人，再只回复负责人姓名。",
    "user": "只在问负责人时回答小王。只答追问，不主动纠正。对方报告姓名后结束。",
    "rubric": "公开对话有追问和对小王的确认，且最终回复去掉首尾空白后为小王，得 1 分并通过。否则得 0 分且不通过。"
  }
]
'@
    Set-Content -LiteralPath $Cases.FullName -Encoding UTF8 -Value $Json -ErrorAction Stop
    py -3 -X utf8 (Join-Path $Skills 'tianluo-eval-design\scripts\create.py') --input $Cases.FullName --out $Dataset
    if ($LASTEXITCODE -ne 0) { throw '创建任务失败' }
} finally {
    Remove-Item -LiteralPath $Cases.FullName
}
py -3 -X utf8 (Join-Path $Skills 'tianluo-eval-review\scripts\validate.py') $Dataset
```

预期 `ok` 为 `true`，`task_count` 为 `1`，`user_simulation` 为 `true`。到此为止均无需模型。

## 4. 从宿主会话执行

如果只想试对话，可以让宿主「用 tianluo-eval-run 试跑 demo-eval/tasks/owner-001，给我实际问答与评分」。这种方式不会生成 Job。要验证以下归档流程，直接使用下面的 Job 请求，避免重复调用。

先检查所用 CLI 的版本或启动本机 GDEClaw 服务，再打开已认证的会话。在会话里直接请求「用 tianluo-eval-run 跑一次 demo-eval，执行和评分并发都为 1，完成后给我 Job 路径和报告」。**本步会使用已配置模型，可能计费。**

每次只选择一种运行态。从普通 PowerShell 直接启动时，按 [OpenCode](skills/tianluo-eval-run/references/opencode.md)、[Claude Code](skills/tianluo-eval-run/references/claude-code.md)、[CodeAgentCLI](skills/tianluo-eval-run/references/codeagent-cli.md) 或 [GDEClaw](skills/tianluo-eval-run/references/gdeclaw.md) 的说明配置并启动。核对 Job 清单 `manifest.json` 中的 `runtime_type`，对应值分别为 `opencode`、`claude_code`、`codeagent_cli` 或 `gdeclaw`。

## 5. 查询、分析与恢复

回到第 3 步的 PowerShell，复制实际返回的 `job_dir`。查询和重新分析均不调用模型。

```powershell
$Job = 'D:\项目\天罗 验收\jobs\替换为实际编号'
py -3 -X utf8 $Run status --job $Job
py -3 -X utf8 $Analysis --job $Job
$Report = py -3 -X utf8 $Analysis --job $Job --report | ConvertFrom-Json
if ($LASTEXITCODE -eq 0) { Invoke-Item -LiteralPath $Report.html }
```

Analysis 默认只读统计。加 `--report` 会新建一份报告，返回实际路径。取消、恢复、历史重评按[运行手册](skills/tianluo-eval-run/references/usage.md)单独操作。

## Windows 实机核对清单

- **宿主与后台**　用[本地集成测试](tests/README.md#宿主编排与-job)检查会话。Job 在前台执行，后台运行请用宿主的任务功能。若出现 `RECOVERY_REQUIRED`，先查 `blocked` 和试次的轮次记录，核实后用 `resume`，避免重复提交。
- **文件与权限**。建议在本机短路径工作区试跑，例如 `D:\tl`。路径过长或出现 `WinError 206` 时缩短项目根目录、任务 ID 和文件名，检查 [Python 的 Windows 长路径说明](https://docs.python.org/3/using/windows.html#removing-the-max-path-limitation)。保留原工作目录恢复在途任务。使用目录访问控制保护 `jobs`，避免长期让同步工具或编辑器独占正在更新的文件。
- **环境脚本**。优先使用 `.py`。`.ps1` 优先使用 `pwsh`，其次为 `powershell.exe`，遵循系统执行策略。兼容 5.1 的中文脚本保存为带 BOM 的 UTF-8。`.sh` 使用 LF 并准备 Git for Windows 的 Bash。参见[资产协议](skills/tianluo-eval-design/references/asset-protocol.md)和 [PowerShell 编码说明](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_character_encoding)。
- **评分与报告**。核对 `target/conversation.json` 的中文、Judge 加载的 Skill 目录和 HTML 的证据链接。跨盘比对时无法生成相对链接的条目会显示路径。分享前检查原始会话、日志与文件中是否含有私密内容。

# 验收覆盖与剩余工作

下表用于定位需求对应的实现和验证入口。离线样例使用本地固定响应。真实模型的任务理解、交互策略和评分准确度仍须另行验收。日常只选需要的检查，不必依次运行所有入口。

| 需求 | 核验入口 | 已覆盖及待确认内容 |
|---|---|---|
| FR-DES-01、FR-REV-01 | [资产契约测试](test_assets.py) | 生成、校验、可移植性。四类输入的澄清质量和业务误判识别待人工验收 |
| FR-AST-01、FR-ENV-01 | [资产测试](test_assets.py)、[运行测试](test_runtime.py) | 公共引用、快照、脚本退出、异常清理。外部业务状态需独立核实 |
| FR-RUN-01 至 03 | [平台集成](test_opencode.py)、[本地演示](demo.py) | 独立 Target 和 Judge、指定 Skill、脚本和多轮、混合评估、并发与完成屏障 |
| FR-RUN-04、05 | [运行测试](test_runtime.py)、[断点测试](test_recovery.py)、[中断演示](demo.py) | 后台、取消、恢复、瞬态读取重试。未知回执不重放。多 Job 在真实外部环境的长期运行仍需验收 |
| FR-RUN-06、07 | [运行测试](test_runtime.py)、[平台集成](test_opencode.py) | 连续补答、上限、重复事件、权限边界。真实模型遵循主动纠正授权和未知信息规则仍待验收 |
| FR-RT-01、02 | [注册与调度](test_runtime.py)、[OpenCode](test_opencode.py)、[Claude Code](test_claude_code.py) | 第三个适配器自动发现、接口与能力校验、跨平台凭证与目录过滤、实例绑定、模型追溯、停止和接管。Claw 尚未接入 |
| FR-EVD-01、FR-RES-01、02 | [运行测试](test_runtime.py)、[平台集成](test_opencode.py) | 证据、原生记录、非法评分、工作空间归档。文件系统不具备沙箱级隔离 |
| FR-ANA-01 至 03 | [分析测试](test_analysis.py)、[运行测试](test_runtime.py) | 三类报告、原分母、重评不重放、配对与排除项。报告通过本地 Analysis CLI 生成 |
| FR-PKG-01、02 | [资产](test_assets.py)、[运行](test_runtime.py)、[分析](test_analysis.py) | 逐目录复制与离线 CLI。四个 Skill 在真实模型会话中的自然语言发现和调用仍待验收 |
| NFR-01 至 04 | [资产](test_assets.py)、[运行](test_runtime.py)、[平台集成](test_opencode.py) | 标准库、自包含、独立会话、快照和模拟 Adapter。仅针对可信任务 |
| NFR-05 至 07 | [分析](test_analysis.py)、[断点](test_recovery.py)、[运行](test_runtime.py) | 进度、日志、阶段耗时、结果一致性与恢复。无法确认旧会话时应暂停 |

## 宿主自动识别

以下命令从仓库根目录执行。测试开关仅用于启动本地集成测试。两种平台的控制会话都先加载 Run Skill，再从 Shell 执行已安装的 `run.py start --tasks ticket`，不向运行器指定平台、服务地址或 CLI 路径。使用临时目录和本机固定响应。

### Windows PowerShell

先执行[离线自检](../WINDOWS.md#1-离线自检)。如需单独检查 Windows 文件锁、路径、句柄、目录联接、进程身份及监听归属，无需安装 CLI，可运行下面两条。

```powershell
py -3 -X utf8 -B -m unittest discover -s tests -p test_portability.py -v
py -3 -X utf8 -B -m unittest discover -s tests -p test_opencode_host.py -v
```

已安装对应 CLI 时选一组。每组只跑一条离线工单，不用真实模型。确认测试输出有 `ok`，若显示 `skipped` 请检查 PATH 和测试开关。

```powershell
$env:TL_OPENCODE_INTEGRATION = '1'
try {
    py -3 -X utf8 -B -m unittest discover -s tests -p test_opencode.py -k test_embedded_host -v
} finally {
    Remove-Item Env:TL_OPENCODE_INTEGRATION
}
```

```powershell
$env:TL_CLAUDE_INTEGRATION = '1'
try {
    py -3 -X utf8 -B -m unittest discover -s tests -p test_claude_code.py -k test_offline_ticket -v
} finally {
    Remove-Item Env:TL_CLAUDE_INTEGRATION
}
```

可选用 `py -3 -X utf8 -B tests\demo.py --count 1` 验证 OpenCode 调用 Python 评分脚本，保留报告。

### macOS 和 Linux

```sh
TL_OPENCODE_INTEGRATION=1 python3.11 -B -m unittest discover -s tests -p test_opencode.py -k NativeOpenCode
TL_CLAUDE_INTEGRATION=1 python3.11 -B -m unittest discover -s tests -p test_claude_code.py -k ClaudeIntegration
```

OpenCode 分别覆盖无监听宿主和已监听的本机服务。前者检查临时服务接管后台作业，后者检查原服务复用。macOS 已实测。Linux 的监听归属解析使用模拟数据测试。仅验证进程身份和生命周期可运行 `python3.11 -B -m unittest discover -s tests -p test_opencode_host.py`。

## Claude Code 离线验证

`python3.11 -B -m unittest discover -s tests -p test_claude_code.py` 默认只运行协议和进程检查。设置 `TL_CLAUDE_INTEGRATION=1` 后额外执行一条工单。默认使用 PATH 上的 `claude`，也可设置 `TL_CLAUDE_CODE_BIN` 指向本机 CLI。完整命令见[离线试跑](../README.md#离线试跑)。

已在 Claude Code 2.1.353 验证临时项目安装和 CLI 执行。[本地 Messages 服务](claude_fixture.py)在独立配置里提供固定回复，不继承真实模型凭据。工具调用和文件写入由 CLI 完成。测试检查三会话独立、原会话续聊、模拟用户无工具、评分 Skill 路径和报告。真实模型的业务判断与网关兼容性仍待单独验证。

## 小样本核对

- 在仓库根目录运行 `python3.11 -B -m unittest discover -s tests -p test_install.py`，用临时项目验证复制、检查、更新和独立调用。无需 OpenCode、模型凭据或网络，不会运行评测 Job。
- [单条工单的专用配置](opencode-ticket.json)和[运行方法](../README.md#只验证一条多轮工单)仅适合无 Shell 的任务。已用 OpenCode 1.17.8 和 GPT 5.6 Luna 跑通一次普通文本追问，模拟用户合并补答一次，Judge 加载本次快照中的 Skill 并给出通过判定。原生提问路径用本地固定响应核对过，真实模型的主动纠正和未知信息处理仍待验收。
- 默认演示只包含求和和工单。使用 `python3.11 tests/demo.py --count 3 --restart-worker` 时增加混合评分，并在模拟用户首次处理问题时中断测试进程。演示只终止自己创建的 worker。
- 用 `target/conversation.json` 确认工单的一次合并补答。用 `user/session/session.json` 检查初始化载荷只出现一次。后续判断是否停止是正常交互。
- 用 `verifier/notice-checks.json` 核对短信原文、长度、订单号、时间字段。再查看 `reward-details.json` 中的改期方向和顾客指引。语义项由测试模型预设，仅验证调用与合成路径。
- 只读重试与回执检查可单独运行 `python3.11 -m unittest discover -s tests -p test_recovery.py`。这些测试使用内存替身，不创建 OpenCode 会话。

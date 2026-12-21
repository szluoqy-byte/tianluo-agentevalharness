# 验证四个 Skill

在仓库根目录运行 `python3.11 -B -m unittest discover -s tests`。默认使用临时目录、模拟 CLI 和回环 HTTP 服务，不调用外部模型。只有显式启用相应开关才跑真实 CLI 集成和大批量场景。固定回复能验证流程，业务质量还需要真实任务和人工抽查。

| 改动 | 建议核验 |
|---|---|
| 任务与评审 | [资产测试](test_assets.py)检查最小任务、批量生成、共享引用、越界路径和快照。再用一个正确的等价答案和一个投机答案试读评分规则。 |
| 运行与恢复 | [运行测试](test_runtime.py)、[断点测试](test_recovery.py)检查范围、并发、证据、权限、交互上限、取消与防重放。 |
| 分析与对比 | [分析测试](test_analysis.py)核对分母、配对、未完成任务、脱敏归档、只读统计和报告。 |
| 安装和跨平台 | [安装测试](test_install.py)、[可移植性](test_portability.py)、[宿主检测](test_opencode_host.py)检查独立复制、更新、路径、锁与进程。 |

可用 `-p test_runtime.py` 等参数只运行某个测试文件。`TL_LARGE_TESTS=1` 会在资产和运行测试中扩大样本量。

## 宿主编排与 Job

[对话试跑](test_native.py)只安装 Run 的 `SKILL.md`，使用[负责人样例](../examples/owner/tasks/owner-001)和本机固定回复。实际 CLI 加载 Skill、分派 Target、接续补答并新建 Judge。测试检查 Target 收到的请求、Judge 按路径读取规则和直接回复判定，以及项目内是否生成 Job。角色分派由测试模型预设，无法验证真实模型会如何选择工具。

从仓库根目录执行，可以单独启用一种平台。

```sh
TL_OPENCODE_INTEGRATION=1 TL_CLAUDE_INTEGRATION=1 python3.11 -B -m unittest discover -s tests -p test_native.py -v
```

下方的完整 Job 测试同样使用临时目录和本机固定回复。控制会话加载 Run Skill，再从 Shell 执行已安装的 `run.py start --tasks ticket`。

### Windows PowerShell

先执行[离线自检](../WINDOWS.md#1-离线自检)。如需单独检查 Windows 文件锁、路径、目录联接、CLI 选择和会话恢复，无需安装 CLI，可运行下面两条。

```powershell
py -3 -X utf8 -B -m unittest discover -s tests -p test_portability.py -v
py -3 -X utf8 -B -m unittest discover -s tests -p test_opencode_host.py -v
```

已安装对应 CLI 时选一组。每组跑对话试验和离线工单，不用真实模型。确认测试输出有 `ok`，若显示 `skipped` 请检查 PATH 和测试开关。

```powershell
$env:TL_OPENCODE_INTEGRATION = '1'
try {
    py -3 -X utf8 -B -m unittest discover -s tests -p test_native.py -k test_opencode -v
    py -3 -X utf8 -B -m unittest discover -s tests -p test_opencode.py -k test_cli_host -v
} finally {
    Remove-Item Env:TL_OPENCODE_INTEGRATION
}
```

```powershell
$env:TL_CLAUDE_INTEGRATION = '1'
try {
    py -3 -X utf8 -B -m unittest discover -s tests -p test_native.py -k test_claude -v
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

OpenCode CLI 集成覆盖标准输入、指定目录、文本续聊、工具拒绝、无工具模拟用户和会话导出。测试中的回环 HTTP 仅为模拟模型提供固定回复。仅验证 CLI 选择和会话标识可运行 `python3.11 -B -m unittest discover -s tests -p test_opencode_host.py`。

## Claude Code 离线验证

`python3.11 -B -m unittest discover -s tests -p test_claude_code.py` 默认只运行协议和进程检查。设置 `TL_CLAUDE_INTEGRATION=1` 后额外执行一条工单。默认使用 PATH 上的 `claude`，也可设置 `TL_CLAUDE_CODE_BIN` 指向本机 CLI。完整命令见上方[宿主编排与 Job](#宿主编排与-job)。

已在 Claude Code 2.1.353 验证临时项目安装和 CLI 执行。[本地 Messages 服务](claude_fixture.py)在独立配置里提供固定回复，不继承真实模型凭据。工具调用和文件写入由 CLI 完成。测试检查三会话独立、原会话续聊、模拟用户无工具、评分 Skill 路径和试次结果。真实模型的业务判断与网关兼容性仍待单独验证。

## CodeAgentCLI 和 GDEClaw 协议验证

默认测试包含以下两组，用例仅使用临时目录，不读取真实登录态。

- [CodeAgentCLI](test_codeagent_cli.py) 用临时进程模拟 stream-json，检查宿主识别、首轮和续聊参数、初始化清单、权限拒绝、模型用量和交付物过滤。
- [GDEClaw](test_gdeclaw.py) 在本机启动临时 HTTP 服务，检查提交、恢复、取消、临时 Skill 清理、同名保护、模拟用户工具调用拦截、重评和 Analysis 汇总。

这两组测试不要求安装对应产品。接入实际版本时，先在专用测试环境跑一条负责人任务，核对会话回执和评分依据，再用工单验证交付目录与权限。

## 小样本核对

- 在仓库根目录运行 `python3.11 -B -m unittest discover -s tests -p test_install.py`，用临时项目验证复制、检查、更新和独立调用。无需 OpenCode、模型凭据或网络，不会运行评测 Job。
- [单条工单的专用配置](opencode-ticket.json)禁用 Shell，勿用于脚本评分样例。在 OpenCode 1.17.8 下用本地固定回复核对过文本追问、合并补答和 Judge 加载路径。真实模型的主动纠正和未知信息处理仍待验收。
- 默认演示只包含求和和工单。使用 `python3.11 tests/demo.py --count 3 --interrupt` 时增加混合评分，并在模拟用户首次处理问题时中断测试进程。演示只终止自己启动的 Run 进程，恢复后再调用 Analysis。
- 用 `target/conversation.json` 确认工单的一次合并补答。用 `user/session/session.json` 检查初始化载荷只出现一次。后续判断是否停止是正常交互。
- 用 `work/judge/output/notice-checks.json` 核对短信原文、长度、订单号、时间字段。再查看 `result.json` 中的分数与依据。工单和短信均无需 Judge 写文件，只有求和脚本产生 `reward.json`。语义判断由测试模型预设，仅验证调用与合成路径。
- 中断恢复和回执检查可单独运行 `python3.11 -m unittest discover -s tests -p test_recovery.py`。这些测试使用内存替身，不创建 OpenCode 会话。

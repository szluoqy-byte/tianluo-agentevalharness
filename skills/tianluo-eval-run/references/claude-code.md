# 连接 Claude Code

适用于 Windows、macOS 和 Linux 上的本地 Claude Code CLI 和 Python 3.11+。使用 Claude Code 自己的模型和认证。不会读取 OpenCode 的模型配置，也不需要启动 OpenCode 服务。

## 准备

1. 按[官方安装说明](https://code.claude.com/docs/en/setup)准备 CLI，并在准备执行评测的环境完成认证。用 `claude --version` 检查。当前在 macOS 上验证过 2.1.353。其他版本须支持下述 CLI 参数和 Skill 加载记录。
2. 在项目内安装技能时，将完整的 `tianluo-eval-run` 放在 `.claude/skills/` 下。自动报告需要同级的 `tianluo-eval-analysis`。从项目打开新会话，可用 `/tianluo-eval-run` 调用。参见 [Claude Code Skills](https://code.claude.com/docs/en/skills)。
3. 只运行可信项目和任务。非交互模式仍可能加载已配置的规则、Hooks 和 MCP 服务。核对权限、模型和工作目录后再开始。模拟用户没有工具权限，天罗不会为其他角色自动批准操作。

## 在 Claude Code 会话内直接运行

用自然语言请求 Run 运行指定的数据集即可。在当前会话的 PowerShell 或 Bash 工具中保留宿主上下文。Run 识别 `CLAUDECODE=1` 或 `CLAUDE_CODE_SESSION_ID`，优先使用宿主提供的 `CLAUDE_CODE_EXECPATH` 绝对路径，缺失时查找 PATH 上的 `claude`。角色子进程沿用模型与认证环境，移除控制会话的 ID 和私有通信通道。两个运行态同时匹配时会停止。

## 可选的普通终端入口

从宿主外部运行时，可以设置 `TL_CLAUDE_CODE_BIN` 为可执行文件名或绝对路径。该显式指定优先于自动查找。仅在 PATH 上安装 CLI 不会触发自动选择。

以下示例从目标项目运行。把 `DATASET` 换成要评测的数据集路径。建议先用 Review 确认任务数量。`start` 可能产生模型费用，`--repeat 1` 会让数据集里的每条任务各执行一次。

Windows 推荐使用原生 `claude.exe`。若要使用 Bash 工具，按[官方安装说明](https://code.claude.com/docs/en/setup)准备 Git for Windows。以下示例在新的 PowerShell 窗口执行，手动变量只在当前进程及子进程中生效。若后续要测试自动识别，先关闭此窗口。

```powershell
$Dataset = Join-Path $PWD.Path 'demo-eval'
$Run = Join-Path $PWD.Path '.claude\skills\tianluo-eval-run\scripts\run.py'
$env:TL_CLAUDE_CODE_BIN = (Get-Command claude -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
py -3 -X utf8 $Run start --workspace $PWD.Path --tasks $Dataset --foreground --target-concurrency 1 --judge-concurrency 1 --repeat 1
```

macOS 和 Linux 使用以下命令。

```sh
DATASET="$PWD/demo-eval"
RUN="$PWD/.claude/skills/tianluo-eval-run/scripts/run.py"
(
  unset TL_OPENCODE_URL
  export TL_CLAUDE_CODE_BIN=claude
  python3.11 "$RUN" start --workspace "$PWD" --tasks "$DATASET" --foreground \
    --target-concurrency 1 --judge-concurrency 1 --repeat 1
)
```

可选环境变量 `TL_CLAUDE_CODE_MODEL` 通过 `--model` 传给三个角色。不设置时由 Claude Code 选择模型。命令不接受 API 密钥参数。若使用自有网关，请在 CLI 的认证环境中设置，避免把凭据放进任务或 Job。

Run 记录配置模型时依次检查 `TL_CLAUDE_CODE_MODEL`、进程的 `ANTHROPIC_MODEL`、用户设置中的 `env.ANTHROPIC_MODEL` 和 `model`。设置文件位于 `$CLAUDE_CONFIG_DIR/settings.json`，默认使用 `~/.claude/settings.json`。读取设置只用于记录。每轮实际模型取自该会话的助手消息和用量记录。成功完成的轮次缺少这两项时，使用该轮初始化事件报告的模型。

## 会话、权限和证据

- 每个角色从自己的工作目录启动 `claude -p`。首次调用指定独立 UUID，后续用 `--resume` 和同一 ID。Target 只接收原始指令和公开补答。使用标准输入传递消息，避免把消息放在进程参数中。
- 多轮任务采用文本追问。已禁用 `AskUserQuestion` 和子代理工具。Target 的中间工具输出不会触发模拟回复。模拟用户禁用内置工具、技能和外部 MCP 配置。只对明确授权的任务启用主动纠正。
- 使用 `dontAsk` 权限模式。需要审批的操作会被拒绝，出现权限拒绝记录时按执行或评估异常处理，不交给模拟用户判断。若需要写文件或运行评分脚本，请事先在专用环境配置必要的最小权限，避免全局放开 Shell。
- Judge 必须成功调用 `Skill`，且原生记录中的实际加载目录须与本次 `judge/.claude/skills/<名称>/` 一致。无法确认时不采信评分。若个人目录中有同名技能，检查是否加载了错误的副本。
- 在 Trial 的各角色目录中查看 `session/session.json` 和 `session/turn-*.jsonl`。前者保留会话和输入索引，后者保留每轮原生事件。原生材料可能包含私有提示、工具参数和业务数据。对外分享前请检查，公开对话单独见 `target/conversation.json`。

## 中断处理

去掉 `--foreground` 可后台运行。保留原工作目录、Claude Code 配置和会话历史，并在恢复时使用原 CLI 路径、模型和认证环境。运行器用操作回执核实上一轮提交。中断后可接管仍在进行的轮次，或读取其已落盘结果。无法确认提交或停止状态时进入 `RECOVERY_REQUIRED`，不盲目重发。取消、恢复、重评和离线分析见[运行手册](usage.md)。

参数说明见 [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) 和[非交互运行](https://code.claude.com/docs/en/headless)。

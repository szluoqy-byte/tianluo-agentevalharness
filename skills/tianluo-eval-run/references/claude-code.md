# Claude Code CLI

在 Claude Code CLI 中调用 Run。纯对话试跑用独立的 [Agent 子会话](https://code.claude.com/docs/en/sub-agents)，多轮使用 [SendMessage 续接](https://code.claude.com/docs/en/sub-agents#resume-subagents)。只收到编号时等待完成通知。以下说明用于完整 Job。

## 选择 CLI

在宿主的 Shell 中保留 `CLAUDECODE=1` 或 `CLAUDE_CODE_SESSION_ID`。优先使用宿主的 `CLAUDE_CODE_EXECPATH` 绝对路径，缺失时查找 PATH 上的 `claude`。普通终端、多版本或缺少标识时，用 `TL_CLAUDE_CODE_BIN` 指定 CLI。不要同时指定另一个平台。在已认证的本地项目目录执行，命令可能产生费用。

```sh
RUN="$PWD/.claude/skills/tianluo-eval-run/scripts/run.py"
TL_CLAUDE_CODE_BIN=claude python3.11 "$RUN" start --tasks ./demo-eval
```

```powershell
$Run = Join-Path $PWD.Path '.claude\skills\tianluo-eval-run\scripts\run.py'
$env:TL_CLAUDE_CODE_BIN = 'claude'
py -3 -X utf8 $Run start --tasks '.\demo-eval'
```

## 执行与归档

- 使用 [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) 的 `claude -p --verbose --output-format stream-json`，本地测试版本为 2.1.353。各角色有独立工作目录，消息经标准输入传递。首轮指定 `--session-id`，后续用 `--resume` 续接。
- 子进程沿用认证与模型配置，移除控制会话 ID 和私有通信通道。`TL_CLAUDE_CODE_MODEL` 可指定三个角色的模型。配置模型依次取该变量、`ANTHROPIC_MODEL`、用户设置中的环境变量和模型名。实际模型取自助手消息、用量记录或成功轮次的初始化事件。
- 使用 `dontAsk`，禁止代批。模拟用户禁用工具、技能和外部 MCP 配置。Target 和 Judge 禁用子代理及 `AskUserQuestion`，多轮用文本追问。项目规则和 Hooks 仍可能生效。
- Judge 须成功调用 `Skill` 并加载本次 `work/judge/.claude/skills/<名称>/`。查看 `<角色>/session/turn-*/events.jsonl` 核实结果。恢复时保留原 CLI、配置目录和会话历史，详见[运行手册](usage.md)。

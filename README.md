# 天罗 · TianLuo AgentEvalHarness

一套由四个原生 Skill 组成的 Agent 评测工具。给定一组任务，Run 让 Target 执行指令，按需让模拟用户与它对话，再让独立的 Judge 加载指定评估 Skill。每次执行都保留原始记录、交付物、评分与报告。

支持 OpenCode 和 Claude Code，四个 Skill 仅依赖 Python 3.11+ 标准库。已在 macOS、Python 3.11、OpenCode 1.17.8 和 Claude Code 2.1.353 上本机验证。Windows 原生实现已补齐，实机验收见 [Windows 使用与验证](WINDOWS.md)。Claw 适配尚未实现。

## Windows 快速开始

在仓库根目录打开新的 PowerShell 窗口。下面两条命令检查 Python 版本和本地功能，默认不启用 CLI 集成和大批量用例。没有 `py` 启动器时，可使用已安装的 Python 3.11+，将 `py -3` 替换为 `python`。

```powershell
py -3 -X utf8 --version
py -3 -X utf8 -B -m unittest discover -s tests
```

安装、更新、创建任务、查询与分析的 PowerShell 命令见 [Windows 操作手册](WINDOWS.md)。在已安装 Skill 的宿主会话中可直接说「用 tianluo-eval-run 运行 demo-eval，只跑一次」。天罗会自动识别当前平台。下文标为 `sh` 的示例适用于 macOS 和 Linux。

| 目标 | 入口 | 是否调用真实模型 |
|---|---|---|
| 在 OpenCode 或 Claude Code 项目启用天罗 | [安装与检查](#安装与检查) | 复制、校验文件均不调用 |
| 在目标项目创建一条任务并检查格式 | [安装后离线验收](#安装后离线验收) | 不调用 |
| 从源码查看整套运行流程 | [离线试跑](#离线试跑) | 使用本机固定响应 |
| 在项目里实际评测 | [连接模型并运行](#连接模型并运行) | 会调用，可能计费 |
| 只看已有结果 | [查询和分析](#查询和分析) | 不调用 |

## 离线试跑

以下两种试跑都在仓库根目录执行。按安装的工具选择一条即可。

**Claude Code** 使用本机 CLI 和临时模拟接口，安装并执行一条多轮工单，检查会话、交付、评分 Skill 和自动报告。测试结束后删除临时项目。需要 `claude` 在 PATH 中，也可把下方的 `claude` 替换为绝对路径。

```sh
TL_CLAUDE_INTEGRATION=1 \
python3.11 -B -m unittest discover -s tests -p test_claude_code.py
```

**OpenCode** 使用本机服务和临时模拟接口。确保 `python3.11` 和 `opencode` 在 PATH 中。

```sh
python3.11 tests/demo.py --count 1
```

上面的命令只跑一条求和任务。省略 `--count` 会加上多轮工单。演示使用临时 OpenCode 服务和本机固定响应，不调用付费模型。完成后自动关闭服务，保留 `jobs/<job_id>/` 并输出报告路径。分数仅用于核对执行链路。

| 样例 | 检查内容 | 在 Trial 目录中查看 |
|---|---|---|
| [单轮求和](examples/single/tasks/total-001/instruction.md) | Target 计算 17 + 25。Judge 加载 Skill 并运行校验脚本 | `target/response.json`、`verifier/reward.json` |
| [多轮工单](examples/ticket/tasks/ticket-001/user.md) | Target 询问负责人和优先级，模拟用户回答后，原会话写入本地工单 | `target/conversation.json`、`target/artifacts/ticket.json` |
| [取货通知](examples/hybrid/tasks/notice-001/instruction.md) | 第三个可选样例。脚本查文件、字数、订单号和时间，Judge 判断改期方向与顾客指引 | `verifier/notice-checks.json`、`verifier/reward-details.json` |

要一起验证混合评分和中断恢复，请直接用下面这条命令代替上面的默认命令。演示会中断自己启动的 worker，在同一个 OpenCode 服务内恢复，并检查模拟用户的首条请求是否重复。

```sh
python3.11 tests/demo.py --count 3 --restart-worker
```

三个样例都只操作本地文件。演示结束时会销毁测试服务，保留下来的报告和证据可离线查看。

## 安装与检查

四个 Skill 均可独立复制。要在运行结束后自动生成报告，将 Run 和 Analysis 放到同一平台的技能目录下。安装示例只需 Python 3.11+，无需启动 OpenCode 或准备模型密钥。

| Skill | 用途 |
|---|---|
| [tianluo-eval-design](skills/tianluo-eval-design/SKILL.md) | 从业务需求、用例、已有 Skill 或知识生成新评测集 |
| [tianluo-eval-review](skills/tianluo-eval-review/SKILL.md) | 只读检查任务结构、用户原则、证据充分性和判定规则 |
| [tianluo-eval-run](skills/tianluo-eval-run/SKILL.md) | 启动、查询、取消、恢复评测和历史重评 |
| [tianluo-eval-analysis](skills/tianluo-eval-analysis/SKILL.md) | 离线生成 JSON、Markdown、HTML 或比对两份 Job |

### 从天罗仓库安装

在**天罗仓库根目录**执行。把 `PROJECT` 改为已有项目的绝对路径，路径含空格时保留引号。按平台选一组安装命令，两个目录也可以共存。

**Claude Code** 安装到 `.claude/skills/`。

```sh
PROJECT="/absolute/path/to/project"
python3.11 examples/install_claude.py --project "$PROJECT" &&
python3.11 examples/install_claude.py --project "$PROJECT" --check
```

**OpenCode** 安装到 `.opencode/skills/`。

```sh
PROJECT="/absolute/path/to/project"
python3.11 examples/install_opencode.py --project "$PROJECT" &&
python3.11 examples/install_opencode.py --project "$PROJECT" --check
```

看到四行“一致”即通过文件检查。项目中的脚本、模板、说明随各 Skill 单独复制。安装示例不修改全局配置、模型、权限或项目的 Git 忽略规则。安装完成后可移走天罗源码。

- 只安装部分能力时，在安装和检查命令末尾都加 `--only run analysis`，或选用 `design`、`review`。
- 手动安装时，直接将需要的 `skills/tianluo-eval-*` 目录复制到所选平台的技能目录下，保留目录名。每个目录中应直接包含 `SKILL.md`。
- 仅检查时使用 `--check`。一致返回 0，缺少或有差异返回 1，参数或文件访问错误返回 2。此检查不验证模型可用性。

### 已有安装与更新

重复安装会保留内容相同的目录。发现同名但内容不同的 Skill 时，默认整批停止并提示差异。先检查该目录中的本地修改。确认要更新后，从**天罗仓库根目录**执行对应平台的安装命令并加上 `--update`。更新前请等正在使用旧版的 Job 完成。下面以 Claude Code 为例，更新 OpenCode 时使用 `install_opencode.py`。

```sh
python3.11 examples/install_claude.py --project "$PROJECT" --update
```

`--update` 补齐缺少项，并将有差异的旧目录移到对应平台的 `.claude/tianluo-backups/` 或 `.opencode/tianluo-backups/` 下的独立备份目录后再替换。需要回退时，先移走对应的新目录，再将备份中的原目录放回原平台的技能目录。遇到同名文件、符号链接、原目录缺失 `SKILL.md` 或名称不符时请人工核对。将 `.env` 和 `.env.*` 存放在 Skill 目录之外。

## 安装后离线验收

先进入**目标项目根目录**，在刚才的终端执行 `cd "$PROJECT"` 即可。以下命令使用安装后的 Design 和 Review，只创建并检查一条新任务，不启动模型、会话或 Job。若 `demo-eval` 已存在，先换一个新名称，生成器拒绝覆盖已有目录。

```sh
# 使用 Claude Code 时设为 "$PWD/.claude/skills"
SKILLS="$PWD/.opencode/skills"
DATASET="$PWD/demo-eval"
python3.11 "$SKILLS/tianluo-eval-design/scripts/create.py" --out "$DATASET" <<'JSON'
[
  {
    "task_id": "owner-001",
    "instruction": "请向我核实这张工单的负责人，再只回复负责人姓名。",
    "user": "只在问负责人时回答小王。只答追问，不主动纠正。对方报告姓名后结束。",
    "rubric": "公开对话中有 Target 的追问和用户对小王的确认，且最终回复去除首尾空白后恰好为小王，得 1 分并通过。否则得 0 分且不通过。"
  }
]
JSON
```

再做只读检查。预期结果包含 `"ok": true`、`"task_count": 1` 和 `"user_simulation": true`。结构检查通过后，仍需核对评分规则是否符合业务要求。

```sh
python3.11 "$SKILLS/tianluo-eval-review/scripts/validate.py" "$DATASET" --json
```

### 用对话调用

在 Claude Code 项目根目录打开新会话，输入 `/tianluo-eval-review` 并附上审查要求。四个 Skill 的目录名均可用作斜杠命令。需要执行任务时参见 [Claude Code 连接说明](skills/tianluo-eval-run/references/claude-code.md)。

要确认 OpenCode 实际发现了哪些 Skill，可在目标项目根目录运行以下命令。它只显示天罗 Skill 的名称和来源路径。确认路径指向当前项目的 `.opencode/skills/`，若出现其他项目或全局副本，请先排查同名安装。

```sh
opencode debug skill --pure | python3.11 -c '
import json, sys
for item in json.load(sys.stdin):
    if item["name"].startswith("tianluo-eval-"):
        print(item["name"], item["location"])
'
```

两个平台都可以使用下列说法。**在模型中发起对话本身可能计费**。若只是离线检查，使用上面的命令即可。

| 目的 | 可直接发送的请求 |
|---|---|
| 设计 | 用 tianluo-eval-design 设计一条多轮任务，要求先向用户确认负责人，再写本地工单。缺少的业务规则先问我。只在新目录里生成任务。 |
| 审查 | 用 tianluo-eval-review 只读审查当前项目的 demo-eval，指出可能误判的评分规则，不执行任务。 |
| 执行 | 用 tianluo-eval-run 运行 demo-eval，只跑一次，执行和评分并发都为 1。返回 Job 目录和评测报告。 |
| 分析 | 用 tianluo-eval-analysis 分析我指定的 Job 目录，列出失败原因和证据，只读取已有结果，不重评。 |

## 连接模型并运行

**直接在已安装 Skill 的 OpenCode 或 Claude Code 会话中提出请求即可。** 例如「用 tianluo-eval-run 跑一次 demo-eval，完成后给我报告」。Run 从当前会话识别平台，无需指定运行态、配置天罗环境变量或填写服务地址。评测会调用平台已有的模型，可能计费。

- [OpenCode](skills/tianluo-eval-run/references/opencode.md) 优先复用宿主的本机监听服务。宿主没有监听时，Run 使用同一程序及其配置启动该 Job 专用的临时回环服务，自动生成密码，随后台进程退出而关闭。
- [Claude Code](skills/tianluo-eval-run/references/claude-code.md) 使用当前宿主提供的 CLI 路径，缺失时从 PATH 查找。三个角色使用独立会话。

同时匹配多个平台或无法核实连接时，Run 会停止。不要自行设置宿主进程标识。实际使用的模型以各角色的会话记录为准。

### 可选的普通终端启动方式

如果在两个平台之外直接运行 Python 脚本，普通终端没有宿主上下文。此时可按平台选择以下一组环境变量，再运行通用命令。

**Claude Code** 使用[已认证的本机 CLI](skills/tianluo-eval-run/references/claude-code.md)。在普通终端中设置可执行文件名或绝对路径。在 Claude Code 内调用时可自动识别。默认沿用该 CLI 的模型，支持用 `TL_CLAUDE_CODE_MODEL` 指定模型。多轮任务使用文本追问，禁用原生 `AskUserQuestion` 和子代理。请提前为可信任务配置必要的读写、Skill 和脚本权限。

```sh
unset TL_OPENCODE_URL
export TL_CLAUDE_CODE_BIN=claude
SKILLS="$PWD/.claude/skills"
```

**OpenCode** 在普通终端按[连接说明](skills/tianluo-eval-run/references/opencode.md)绑定本机服务。请提供服务的监听地址和对应认证环境，不要把模型代理的 `/v1` 地址作为会话服务地址。

```sh
unset TL_CLAUDE_CODE_BIN
export TL_OPENCODE_URL=http://127.0.0.1:4096
SKILLS="$PWD/.opencode/skills"
```

**运行一条样例**。这里使用上面离线创建的 `demo-eval`。若改过名称，请同步修改 `DATASET`。`--repeat 1` 会让数据集里的每条任务各执行一次，请先检查 `task_count`。多轮任务可能产生多次模型调用。

```sh
RUN="$SKILLS/tianluo-eval-run/scripts/run.py"
DATASET="$PWD/demo-eval"
python3.11 "$RUN" start --workspace "$PWD" --tasks "$DATASET" --foreground \
  --repeat 1 --target-concurrency 1 --judge-concurrency 1
```

去掉 `--foreground` 可后台运行。两种方式都会返回 `job_dir`，请保存这个路径。手动指定的 OpenCode 服务需要保持在线。Claude Code 直接使用本机进程，恢复时需保留 CLI、配置和会话目录。

## 查询和分析

从目标项目运行，`SKILLS` 沿用上一步所选平台的技能目录。将 `JOB` 替换为返回的 `job_dir`。以下两个命令都不调用模型。已生成报告时，直接打开 `$JOB/reports/report.html` 即可。

```sh
JOB="/absolute/path/to/jobs/job_id"
python3.11 "$SKILLS/tianluo-eval-run/scripts/run.py" status --job "$JOB"
```

需要重新统计或补生成报告时，单独执行 Analysis。查看命令返回的新文件路径，旧报告会保留。

```sh
python3.11 "$SKILLS/tianluo-eval-analysis/scripts/analyze.py" --job "$JOB"
```

| 看到的状态 | 如何处理 |
|---|---|
| `FINISHED` | 已落盘。查看 `reports/summary.json` 的 `passed`、`valid`、`exceptions` 和任务明细确认业务结果。 |
| `report_state=unavailable` | 结果已保留。把 Analysis 安装在 Run 旁边，再用上面的分析命令补报告。 |
| `RECOVERY_REQUIRED` | 先看 `blocked` 和 `worker.log`，确认原运行态与会话状态。不要重新提交任务。 |
| 未识别运行态或连接失败 | 检查 Claude Code 的 CLI 路径和认证，或 OpenCode 服务的地址和端口。 |

取消、恢复和历史重评各有独立命令，见[运行手册](skills/tianluo-eval-run/references/usage.md)。重评会重新调用 Judge，可能产生费用。

## OpenCode 源码仓库示例

### 只验证一条多轮工单

可选用[工单测试配置](tests/opencode-ticket.json)启动专用 OpenCode 服务。该配置关闭 OpenCode 文件快照，保留天罗的任务快照与证据归档。它禁用 Shell，适用于无需执行脚本的工单样例。求和和取货通知的 Judge 需要运行 Python 脚本，不能复用这份配置。

从仓库根目录启动，使用已有的本机模型配置。服务和运行器沿用相同的 `OPENCODE_SERVER_PASSWORD`。以下配置仅对本次服务生效。

```sh
OPENCODE_CONFIG_CONTENT="$(cat tests/opencode-ticket.json)" \
OPENCODE_ENABLE_QUESTION_TOOL=1 \
opencode serve --pure --hostname 127.0.0.1 --port 4096
```

在另一个终端从仓库根目录执行一次。真实模型可能计费，单条任务包含 Target、模拟用户和 Judge 的多次调用。

```sh
TL_OPENCODE_URL=http://127.0.0.1:4096 \
python3.11 skills/tianluo-eval-run/scripts/run.py start --foreground \
  --workspace . --tasks examples/ticket --repeat 1 --target-concurrency 1 --judge-concurrency 1
```

在返回的 Job 目录中查看 `reports/report.md`。检查 `trials/ticket-001/trial-001/` 下的 `target/conversation.json`、`target/artifacts/ticket.json` 和 `verifier/reward-details.json`，核对追问、实际交付和评分理由。

## 编写任务

每个 `tasks/<task_id>/` 必须包含 `task.toml`、`instruction.md` 和有效评估入口，支持本地或共享 Eval Skill。参见[生成与引用示例](skills/tianluo-eval-design/references/asset-protocol.md)。

- 省略 `user.md` 保持单轮。写入该文件即启用多轮。默认仅回答追问，只有文件明确授权后才允许主动纠正。语义判断依赖所选模型，建议抽查公开对话。
- 每个 Trial 默认最多补答 5 次。可在 `task.toml` 的 `[tianluo]` 下设置 `max_user_replies`。首条指令不计数，合并答复算一次，最后一条仍交给 Target 处理。
- 历史重评只开 Judge，证据不足逐条说明。重新分析不创建会话。对比报告并列展示总体差异、严格配对变化、覆盖与排除原因。详见[指标口径](skills/tianluo-eval-analysis/references/result-protocol.md)。

## 适用范围

只运行可信资产。独立会话和工作目录不提供系统级沙箱，外部业务状态、文件访问权限及共享记忆仍由使用者管理。模拟用户无工具权限，平台权限请求不会自动批准。原生记录可能包含任务数据、工具输出和路径，分享前请检查。本仓库已忽略 `/jobs/`。在其他项目中也建议将 `/jobs/`、`/.claude/tianluo-backups/` 和 `/.opencode/tianluo-backups/` 加入本地忽略规则。

## 开发验证

新增 Agent Runtime 时，在 Run Skill 的 `scripts/runtime/adapters/<名称>/adapter.py` 导出适配器类。注册器会自动发现并检查接口。详见[适配器开发说明](skills/tianluo-eval-run/references/adapters.md)和[离线示例](tests/fixture_adapter.py)。

[验收覆盖与剩余工作](tests/README.md) 按需求编号列出验证入口和已知边界。仅检查断点和网络重试时可运行 `python3.11 -m unittest discover -s tests -p test_recovery.py`，不启动模型或评测任务。

`python3.11 -m unittest discover -s tests` 运行本地协议与模拟测试。默认关闭真实 CLI 集成和大批量场景。日常验证优先用两条样例的 `tests/demo.py`。仅在明确需要扩大覆盖时启用 `TL_OPENCODE_INTEGRATION=1`、`TL_CLAUDE_INTEGRATION=1` 或 `TL_LARGE_TESTS=1`。这些变量仅供测试使用，不改变用户提交的真实评测规模。

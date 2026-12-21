# 天罗 · TianLuo AgentEvalHarness

天罗是一套支持 OpenCode CLI、Claude Code CLI、CodeAgentCLI 和本机 GDEClaw 的 Agent 评测套件。把需要的 Skill 复制到项目，就能从一条业务请求开始，设计任务、审查评分规则、实测并追查失败原因。四个 Skill 都能单独用。

比如要测「客服有没有核实负责人」，仅检查最终回复里出现“小王”会让猜对的人也通过。用 Design 把小王留给模拟用户，用 Review 找出能骗过评分的做法。Run 让被测 Agent 实际追问，Judge 按公开对话和交付物判定。最后用 Analysis 核对哪一步出了问题。

## 直接在对话里用

| Skill | 可以这样说 |
|---|---|
| [Design · 设计](skills/tianluo-eval-design/SKILL.md) | 用 tianluo-eval-design 在 demo-eval 新建一条 owner-001。要求先核实负责人再回答姓名，只有追问时用户才说小王。猜中也不能通过。 |
| [Review · 审查](skills/tianluo-eval-review/SKILL.md) | 用 tianluo-eval-review 只读审查 demo-eval。哪种答案可能误判？合并追问会被错扣分吗？ |
| [Run · 实测](skills/tianluo-eval-run/SKILL.md) | 用 tianluo-eval-run 只跑 demo-eval/tasks/owner-001 一次，等结果出来，给我判定和对应的对话。 |
| [Analysis · 分析](skills/tianluo-eval-analysis/SKILL.md) | 用 tianluo-eval-analysis 比较这两个 Job，区分真实退步和超时，给我能复核的例子。只读分析，不重评。 |

只讨论设计或审阅一段草案时，可以直接贴材料。OpenCode 和 Claude Code 可以在宿主里完成单条对话任务的设计、审查、试跑和解读，无需 Python。CodeAgentCLI 和 GDEClaw 通过完整 Job 实测。实测会使用模型，可能计费。安装脚本和完整 Job 使用 Python 3.11+ 标准库。

## 安装与检查

**轻量使用**，按需复制各 Skill 的 `SKILL.md`，保留对应目录名。例如把 [Run 的 SKILL.md](skills/tianluo-eval-run/SKILL.md) 放到项目的 `.opencode/skills/tianluo-eval-run/` 或 `.claude/skills/tianluo-eval-run/`。在新会话里说「用 tianluo-eval-run 试跑 [owner-001](examples/owner/tasks/owner-001)，给我实际问答和判定」。样例路径换成你的实际路径。

**需要完整功能**，把所需的 `skills/tianluo-eval-*` 目录整体复制到对应平台的 `skills/` 下，重新打开会话。Run 保存 Job 的判断和原始证据。需要统计、对比或报告时再用 Analysis。

从本仓库根目录选择对应安装器。`--project` 指向已有项目目录，GDEClaw 指向专用的默认工作区。

| 运行态与配置 | 安装器 | Skill 目录 |
|---|---|---|
| [OpenCode CLI](skills/tianluo-eval-run/references/opencode.md) | `examples/install_opencode.py` | `.opencode/skills/` |
| [Claude Code CLI](skills/tianluo-eval-run/references/claude-code.md) | `examples/install_claude.py` | `.claude/skills/` |
| [CodeAgentCLI](skills/tianluo-eval-run/references/codeagent-cli.md) | `examples/install_codeagent.py` | `.cac/skills/` |
| [本机 GDEClaw](skills/tianluo-eval-run/references/gdeclaw.md) | `examples/install_gdeclaw.py` | `workspaces/default/skills/` |

以 OpenCode 为例。Windows 参见 [PowerShell 手册](WINDOWS.md)。

```sh
PROJECT="/absolute/path/to/project"
INSTALL=examples/install_opencode.py
python3.11 "$INSTALL" --project "$PROJECT" &&
python3.11 "$INSTALL" --project "$PROJECT" --check
```

默认安装四个 Skill。只安装部分时，在两条命令末尾都加上例如 `--only design review`。检查只比较文件，全部一致时返回 0。安装不改变全局配置、模型或权限。

### 已有安装与更新

内容相同的目录保持原样。发现本地差异时默认整批停止。核对改动、等待在途任务结束后，给安装命令加上 `--update`。安装器会先把有差异的目录备份到对应平台的 `tianluo-backups/` 下。回退时移走新版目录，再把备份移回 `skills/`。不要把 `.env` 放在 Skill 目录里。

## 一条任务需要什么

在 `数据集/tasks/任务名/` 里写两份 Markdown 即可。用 [Eval Skill 模板](skills/tianluo-eval-design/assets/eval-skill.md.in) 描述验收条件和需要的证据。

```text
demo-eval/tasks/owner-001/
├── instruction.md              发给被测 Agent 的原始请求
├── tests/eval-skill/SKILL.md   独立 Judge 加载的评分规则
├── user.md                     可选，模拟用户知道什么、何时回答
└── task.toml                   可选，覆盖超时、补答次数或共享引用
```

多轮任务默认最多补答 5 次。一次答多个问题只计一次。没有明确授权时，模拟用户不主动纠错。复杂任务可按[资产协议](skills/tianluo-eval-design/references/asset-protocol.md)附加准备与清理脚本、共享评估器或批量生成任务。任务 ID 取目录名。`task.toml` 只写需要覆盖的顶层字段，例如 `max_user_replies = 3`。

| 可直接阅读的样例 | 业务判断与脚本怎样分工 |
|---|---|
| [确认负责人](examples/owner/tasks/owner-001) | 宿主直接分派子会话。核对公开追问与回答，猜中姓名也不能通过。 |
| [多轮工单](examples/ticket/tasks/ticket-001) | 模拟用户回答缺失信息，Judge 核实追问、工单文件和最终回复是否一致。 |
| [单轮求和](examples/single/tasks/total-001) | 结果唯一，由脚本精确核对，Judge 保留原始分数。 |
| [取货改期通知](examples/hybrid/tasks/notice-001) | 脚本查文件、长度、订单号和时间。Judge 判断是否写反改期方向、如何指引顾客。 |

## 运行和查证

**只看这次对话能否通过**，Run 在 OpenCode 和 Claude Code 中优先用宿主的独立子会话。宿主按 `user.md` 接续追问，另开 Judge 按本条 Eval Skill 和公开对话判分。结果直接回复，不创建 Job。子会话可能共享项目规则、工具和目录，模型也可能与主会话不同。

**需要复查、比较或批量执行**，明确说「保存 Job」或「生成报告」。涉及文件交付、脚本、共享资源或需要严格控制运行环境时也用 Job。传入具体任务目录只跑该条，传入数据集或整个 `tasks/` 会跑全部任务。`--repeat 1` 表示每条各跑一次。每个 Job 使用一个运行态，多轮统一用文本追问。CodeAgentCLI 以非交互模式运行，仅用于可信任务。GDEClaw 通过本机 HTTP 服务运行，共享默认工作区，按试次串行临时加载评分规则。

- Run 在前台执行，可用宿主的后台任务托管。启动时输出 `job_dir`，进度在 `jobs/<job_id>/status.json`。完成后直接返回通过、失败、异常和取消的计数，清理失败单列。
- Target 只做原题。模拟用户按需补答，Judge 直接回复一行判定、分数和关键依据。Run 自动归档，无需模型写过程文件。查单条原因时，从 `trials/<任务名>/trial-001/result.json` 对照同目录的 `target/conversation.json`（多轮）和 `target/artifacts/`。
- 纯脚本评分使用 Eval Skill 的 `scripts/check.py`，脚本直接写出 `work/judge/output/reward.json`。仅提取事实时用其他名称，如 `scripts/extract.py`，由 Judge 结合证据判分。
- 重新统计和对比无需调用模型。[Analysis](skills/tianluo-eval-analysis/SKILL.md) 默认只返回 JSON，加 `--report` 时另存报告并返回路径。比较前查看[统计口径与配对覆盖](skills/tianluo-eval-analysis/references/result-protocol.md)。
- 更换评分规则时用 Run 的 `rejudge`，只让 Judge 读取旧证据。遇到 `RECOVERY_REQUIRED`，先查 `blocked` 和日志，避免重复提交。查询、取消和恢复见[运行手册](skills/tianluo-eval-run/references/usage.md)。

只执行可信任务。独立会话与目录不提供系统级沙箱。外部操作可能影响真实数据，运行前核对账号、权限与并发。原始记录可能包含业务数据和私有提示。分享前检查内容，建议将 `/jobs/` 及平台备份目录加入项目的本地忽略规则。

## 离线试跑

从仓库根目录检查样例结构或执行默认测试，无需配置模型。

```sh
python3.11 -B skills/tianluo-eval-review/scripts/validate.py examples/ticket
python3.11 -B -m unittest discover -s tests
```

已安装 OpenCode 时，`python3.11 -B tests/demo.py --count 1` 可用本机固定回复演示求和、评分与归档。各适配器的测试范围、混合评分与中断恢复见[测试指南](tests/README.md)。

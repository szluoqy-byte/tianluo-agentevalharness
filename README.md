# 天罗 · TianLuo AgentEvalHarness

天罗发布四个可独立使用的 [Skill](skills)。在自己的 Agent Runtime 里直接说要测什么、要看什么结果。宿主负责交互与编排，Run 按需调用适配器和本地脚本。

## 在宿主会话里使用

四个入口按需调用，不要求走完全部步骤。以「客服有没有核实负责人」为例，直接猜中姓名也可能是一次失败。

| Skill | 可以这样说 |
|---|---|
| [Design · 设计](skills/tianluo-eval-design/SKILL.md) | 用 tianluo-eval-design 在 demo-eval 新建任务 owner-001。要求先核实负责人再回答姓名，只有追问时用户才说小王。猜中也不能通过。 |
| [Review · 审查](skills/tianluo-eval-review/SKILL.md) | 用 tianluo-eval-review 只读审查 demo-eval。只看最后一句会不会误判？合并追问会被错扣分吗？ |
| [Run · 实测](skills/tianluo-eval-run/SKILL.md) | 用 tianluo-eval-run 临时试跑 demo-eval/tasks/owner-001 一次，给我实际问答和判定。 |
| [Analysis · 分析](skills/tianluo-eval-analysis/SKILL.md) | 用 tianluo-eval-analysis 看这次试跑。它真的追问了吗？指出决定判定的原话。 |

讨论方案和审查草案可以直接贴材料。纯对话试跑需要宿主能独立分派和续接子会话。设计、审查、试跑和解读这类对话都可以只用 `SKILL.md`。批量、脚本和归档需要相应 Skill 的完整目录与 Python 3.11+ 标准库。[Windows 注意事项](WINDOWS.md)

## 选对执行范围

**临时试跑**适合凭公开问答就能判定的任务。宿主把原题交给独立的被测 Agent（Target），按 `user.md` 接续追问，另开评分者（Judge）按规则和公开问答判分。结果直接回复，不创建 Job。

**保存 Job**适合批量、指定运行环境、文件交付、脚本、共享引用、严格计时或需要复查的评测。在会话里说「用 tianluo-eval-run 跑 demo-eval 全部任务，每条两次，保存 Job，完成后给我异常计数」。指定任务目录只跑该条，指定数据集或整个 `tasks/` 会跑全部。

- Run 自动识别当前运行态，只加载匹配的适配器。识别冲突时会停止。宿主等待或后台托管同一进程，返回 Job 路径、进度、通过、失败、异常和清理情况。可继续在会话里查询、取消或恢复。
- **脚本判分**　评分目录下的 `judge.py` 是框架级保留入口。存在时，Run 用本机 Python 直接执行，由脚本最终判分，无需 Skill 和 Judge Agent。脚本异常或评分无效时记评分异常，不补判。
- **Agent 判分**　没有 `judge.py` 时，Run 为每个 Judge 会话复制 `judge-skill/` 并分配唯一临时名称。不同用例可以使用相同的 Skill 名称。Judge Agent 原生加载副本，按需调用辅助脚本，给出判定、分数和依据。Run 核实加载回执，无法核实时不计业务分。
- **自定义指标**　脚本和 Judge Agent 共用[评分 JSON 协议](skills/tianluo-eval-run/references/usage.md#评分-json-协议)。在用例中直接定义 `judge_metrics`，如改期时间准确性、短信字数。Run 将其保存在每个试次的 `result.json` 中，指标如何影响总分由用例决定。
- **指标统计**　Analysis 按原名合并不同用例的同名指标，每项只统计有值的有效试次，缺失不补零。请保证同名指标的含义和单位一致。跨 Job 比较只用严格配对且双方都有该指标的试次，单侧有值的数量另列。见[自定义指标统计](skills/tianluo-eval-analysis/references/result-protocol.md#judge-自定义指标)。

**利用已有结果**可以减少重复调用。

| 想做什么 | 在会话里这样说 |
|---|---|
| 看摘要 | 用 tianluo-eval-analysis 统计这个 Job，分开给我总体通过率、有效通过率和异常。 |
| 看自定义指标 | 汇总短信的 time_accuracy 和 char_count，列出各自的样本数和均值，找出时间写反的用例。 |
| 看稳定性 | 这批任务每条执行了 4 次。比较 pass@4 和 pass^4，列出有时通过、有时失败的用例。 |
| 查失败 | 只分析任务 owner-001 第 2 次失败的原因，给出证据。 |
| 比较版本 | 对比这两个 Job，区分可比任务的退步和超时，保存完整报告。 |
| 重评 | 用 tianluo-eval-run 按更新后的 demo-eval，只重评评分规则有变化的任务。对比原 Job，告诉我哪些判定变了。 |

运行时使用 `--repeat 4`，Analysis 会自动给出 k 从 1 到 4 的 `pass@k`（至少一次通过）和 `pass^k`（每次都通过）。仅纳入全部试次均有有效判定的用例。见[重复评测稳定性](skills/tianluo-eval-analysis/references/result-protocol.md#重复评测稳定性)。

重评沿用原证据和重复次数，按本次生效的评分入口逐条选择评分方式。选中任务全为脚本评分时无需模型宿主。默认全量重评，只评变化项时按评分资产筛选，无变化不创建 Job。[统计口径](skills/tianluo-eval-analysis/references/result-protocol.md) · [运行手册](skills/tianluo-eval-run/references/usage.md)

## 一条任务需要什么

在 `数据集/tasks/任务名/` 下提供原始请求和一个评分入口。目录名就是任务 ID。以下两条任务各需两个文件。

```text
demo-eval/tasks/
├── total-001/
│   ├── instruction.md
│   └── tests/judge.py                 脚本判分
└── reply-001/
    ├── instruction.md
    └── tests/judge-skill/SKILL.md     Agent 判分
```

评分目录默认为 `tests/`。可在 `task.toml` 用 `judge_dir` 指向共享评分目录。两个入口并存时 `judge.py` 优先，Review 提示闲置的 Judge Skill。缺少两个入口时任务无效。

需要多轮问答时添加 `user.md`。模拟用户直接回复正文，支持多行，合并回答计一次，默认最多补答 5 次。无需再答时单独返回 `@stop`。默认只答所问，可更正问错的值。主动纠错需在 `user.md` 单独写 `@correct 触发条件和允许公开的答复`，每行限一次。见[模拟用户答复规则](skills/tianluo-eval-run/references/usage.md#模拟用户如何答复)。共享规则、批量生成和环境脚本见[资产协议](skills/tianluo-eval-design/references/asset-protocol.md)。

| 样例 | 判定重点 |
|---|---|
| [确认负责人](examples/owner/tasks/owner-001) | 追问与确认的先后顺序 |
| [多轮工单](examples/ticket/tasks/ticket-001) | 问答、文件和最终回复是否一致 |
| [单轮求和](examples/single/tasks/total-001) | 脚本精确核对结果 |
| [取货改期通知](examples/hybrid/tasks/notice-001) | 脚本提取事实，Judge 判断改期方向和行动指引 |

只运行可信任务。模型调用可能计费，外部操作可能影响真实数据。独立会话和目录无法保证系统级隔离，运行前核对权限、账号与并发。Job 原始记录可能含私有提示和业务数据，分享前请检查。

## 开发与验证

新增运行态只需在 [Run 适配器目录](skills/tianluo-eval-run/scripts/runtime/adapters) 添加一个 Python 文件。声明宿主标识、权限与隔离要求，模块说明直接作为运行态帮助。见[单文件适配器指南](skills/tianluo-eval-run/references/adapter.md)和[离线测试指南](tests/README.md)。

# Job 结果协议

统计脚本读取下列 UTF-8 文件，不打开原生会话或交付物，也不依赖原任务和运行服务。任务名须在忽略大小写后唯一，能作为 Windows 文件名。拒绝链接和目录联接。`evidence_path` 只能指向本试次的 `target/evidence.json`，使用相对路径和正斜杠。

| 文件 | 如何使用 |
|---|---|
| `manifest.json` | 读取 `job_id`、`mode`（full 或 rejudge）、`repeat`、运行态信息、创建时间和任务列表。任务包含 `task_id`、`input_hash`、`eval_hash` 和计划评分方式 `grading_mode`。 |
| `status.json` | 核对 `job_id`、`state`、`planned` 和 `terminal`。计划数等于任务数乘重复次数。 |
| `trials/<task_id>/<trial_id>/result.json` | 按任务和 `repeat_index` 对齐。计数以 `phase=TERMINAL` 的试次为准。仅 `outcome=COMPLETED` 可给出判定与评分。直接读 `reason`、可选的 `judge_metrics` 和运行指标 `metrics`，耗时以秒计，Token 按角色和指标分开。 |

## 单 Job

`grading_modes` 按已结束试次的 `grading_mode` 计数。进入评分阶段才记录 `script`（Run 直接执行 `judge.py`）或 `judge`（Judge Agent 加载 Judge Skill 后最终判分）。两者均用 `judge_duration_sec` 记录评分耗时。脚本评分没有 Judge 会话、模型或 Token。

配置模型来自 `manifest.json` 的 `model`。各试次的 `metrics.actual_models` 按 `target`、`user`、`judge` 去重汇总。重评只统计本次实际调用的 Judge，纯脚本重评的运行态为 `local-python`。缺失时显示 N/A，不用配置值推断。

总体通过率以计划数为分母，有效通过率以有效判定数为分母。有效评估率和完成率的分母都是计划数。只对有效判定计算平均分。异常和取消不记业务失败。清理失败单列，不修改分数。P95 使用从小到大排序后第 `ceil(0.95 × 样本数)` 个值。无可用样本或分母为零时，JSON 为 null，文档显示 N/A。

历史重评按 `evidence_status` 区分 sufficient、insufficient 和 unknown。用 `selected / parent_planned` 表示本次选取范围。重评覆盖率 `coverage` 为证据足够数除以本次选取数。全量重评时选取数等于原计划数。记录为证据不足的任务没有业务判定。证据足够但评估发生技术异常时，重评覆盖率可高于有效评估率。

## Judge 自定义指标

Analysis 直接读取试次的 `judge_metrics` 对象。指标名须唯一且不全为空白，值须为有限整数或小数。布尔指标用 0 或 1。非法归档会报错，不发布报告。指标名按原文精确匹配，区分大小写。用例作者负责保证同名指标的定义和单位一致，含义不同时可分别命名为 `sms.format_correct` 和 `ticket.format_correct`。

单 Job 的 `judge_metrics` 按指标名分别汇总。仅纳入已结束且判定有效（通过或业务失败）的试次。每次实际返回的数值各占一份权重，零值计入，缺失省略。每项包含涉及的不同用例数 `task_count`、试次数 `count`、算术均值 `mean`、最小值 `min` 和最大值 `max`。不推断单位或优劣方向，不影响通过率和平均分。

完整 JSON 的 `trials` 保留各试次返回的原始指标。Markdown 和 HTML 在试次明细中用一列展示，HTML 中超过三项时可展开。没有可统计的指标时，汇总对象为空，报告隐藏相应板块和列。

## 重复评测稳定性

当 `repeat > 1` 时，Analysis 自动生成 `stability`。每个用例计划执行 n 次，仅当 n 次均已结束并获得有效判定时，才计为完整用例。以 `verdict=pass` 的次数作为 c，分数和自定义指标不参与判定。统计沿用 [HumanEval 的 pass@k](https://arxiv.org/pdf/2107.03374#page=3) 和 [τ-bench 的 pass^k](https://arxiv.org/pdf/2406.12045#page=5)。

对每个 k（1 到 n），从同一用例的 n 次记录中等概率选出 k 次，不放回。C(n,k) 表示组合数，k 大于可选次数时取 0。对完整用例等权平均后写入 `stability.by_k`。

| 指标 | JSON 字段 | 每个用例的计算方式 |
|---|---|---|
| 至少一次通过 `pass@k` | `pass_at_k` | 1 − C(n−c,k) / C(n,k) |
| 每次都通过 `pass^k` | `pass_hat_k` | C(c,k) / C(n,k) |

例如某用例 4 次中通过 2 次，选 2 次有 6 种组合。5 种至少通过一次，1 种全部通过，因此 `pass@2` 为 83.3%，`pass^2` 为 16.7%。k 为 1 时两者相等。k 为 n 时分别表示至少一次通过和始终通过的用例占比。

- `task_count` 是计划用例数，`complete` 和 `incomplete` 按用例计数。未结束、异常、取消或缺证的试次使所属用例在所有 k 下都排除。没有完整用例时各项比率为 null。原有有效通过率仍涵盖所有有效试次，可能与 `pass@1` 不同。
- 完整用例分为始终通过 `all_pass`、始终失败 `all_fail`、判定波动 `mixed`。各自的 `_rate` 都以完整用例数为分母。
- 完整 JSON 的 `stability.tasks` 按任务 ID 列出有效次数、通过次数、通过率、平均分、分数总体标准差和判定状态。样本不完整的用例也保留已有有效试次的统计。自定义指标各自按有值试次计算样本数、均值、范围和总体标准差。少于两个样本时标准差为 null。

把这些比例解读为未来表现时，需要同一用例的各次尝试条件一致且相互独立。判定波动也可能来自模拟用户、Judge 或环境。重评沿用原有试次，不会增加独立执行次数。

## 双 Job

`baseline` 与 `candidate` 保存两侧全量结果，`overall_delta` 计算总体指标变化。`paired` 统计可比部分与排除原因，`pairs` 列出逐项判定、分差和变更类型。仅同一任务、相同重复序号、两项版本均可核实且相同、双方均有有效评分的记录参与配对。覆盖率为配对数除以双方计划键的并集数。新增、缺失、版本不可核实或变更、无有效评分依次排除，每项仅计算一次。没有配对时不推断趋势。

两侧的计划重复次数相同且大于 1 时，`paired.stability` 只纳入每次均严格配对的用例，`task_count` 给出用例数。`by_k` 在同一批用例上分别计算两侧的 `pass@k`、`pass^k` 和对照减基线的差值。无共同完整用例时各项为 null。重复次数不同时省略稳定性差值。

`paired.judge_metrics` 只在严格配对的试次中，逐项统计双方都有值的配对数 `count`、基线均值 `baseline_mean`、对照均值 `candidate_mean` 和对照减基线的平均变化 `mean_delta`。仅一侧有值时分别计入 `baseline_only` 或 `candidate_only`。无共同样本时两侧配对均值和变化均为 null，报告显示 N/A。已排除的试次不计入单侧数量。

例如，两个严格配对的试次在基线的 `time_accuracy` 分别为 1 和 0，对照只在第一个试次返回 1。全量均值分别为 0.5 和 1，配对均值都为 1，平均变化为 0，仅基线有值 1 次。

重评与其原 Job 直接比较时，未入选项标为 `not_selected`。若重评范围小于原计划且双方计划键不同，`overall_delta` 各项为 null。仅评分版本变化且输入相同的原始证据另列为 `rule_changes`，分别统计两侧均有效的判定转移、平均分差和缺少有效判定的数量。它们不参与严格配对，不能据此归因于被测 Agent。

## 输出

默认只输出汇总指标和 `examples` 样例位置，无逐条路径、版本哈希和判定原文。加 `--details` 输出含 `tasks`、`trials` 及对比 `pairs` 的完整 JSON，不写文件。若需要保存，直接用 `--report`，在基线 Job 的 `reports/` 下新建独立目录，包含 `summary.json`、`report.md`、`report.html`。完整、部分和对比报告分别以 `job-`、`partial-`、`compare-` 开头。历史报告、证据与状态保持原样。

Markdown 和 HTML 中的证据链接使用相对 URL，中文、空格及 `#` 等字符会编码。基线与对照在不同盘符或不同网络共享上时，对照明细改为显示 Job 内的相对路径，可从对照 Job 根目录打开。证据链接不嵌入绝对文件地址。

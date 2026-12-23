# Job 结果协议

统计脚本读取下列 UTF-8 文件，不打开原生会话或交付物，也不依赖原任务和运行服务。任务名须在忽略大小写后唯一，能作为 Windows 文件名。拒绝链接和目录联接。`evidence_path` 只能指向本试次的 `target/evidence.json`，使用相对路径和正斜杠。

| 文件 | 如何使用 |
|---|---|
| `manifest.json` | 读取 `job_id`、`mode`（full 或 rejudge）、`repeat`、运行态信息、创建时间和任务列表。任务包含 `task_id`、`input_hash`、`eval_hash` 和计划评分方式 `grading_mode`。 |
| `status.json` | 核对 `job_id`、`state`、`planned` 和 `terminal`。计划数等于任务数乘重复次数。 |
| `trials/<task_id>/<trial_id>/result.json` | 按任务和 `repeat_index` 对齐。计数以 `phase=TERMINAL` 的试次为准。仅 `outcome=COMPLETED` 可给出判定与评分。直接读 `reason` 和 `metrics`，耗时以秒计，Token 按角色和指标分开。 |

## 单 Job

`grading_modes` 按已结束试次的 `grading_mode` 计数。进入评分阶段才记录 `script`（Run 直接执行 `judge.py`）或 `judge`（Judge Agent 加载 Judge Skill 后最终判分）。两者均用 `judge_duration_sec` 记录评分耗时。脚本评分没有 Judge 会话、模型或 Token。

配置模型来自 `manifest.json` 的 `model`。各试次的 `metrics.actual_models` 按 `target`、`user`、`judge` 去重汇总。重评只统计本次实际调用的 Judge，纯脚本重评的运行态为 `local-python`。缺失时显示 N/A，不用配置值推断。

总体通过率以计划数为分母，有效通过率以有效判定数为分母。有效评估率和完成率的分母都是计划数。只对有效判定计算平均分。异常和取消不记业务失败。清理失败单列，不修改分数。P95 使用从小到大排序后第 `ceil(0.95 × 样本数)` 个值。无可用样本或分母为零时，JSON 为 null，文档显示 N/A。

历史重评按 `evidence_status` 区分 sufficient、insufficient 和 unknown。用 `selected / parent_planned` 表示本次选取范围。重评覆盖率 `coverage` 为证据足够数除以本次选取数。全量重评时选取数等于原计划数。记录为证据不足的任务没有业务判定。证据足够但评估发生技术异常时，重评覆盖率可高于有效评估率。

## 双 Job

`baseline` 与 `candidate` 保存两侧全量结果，`overall_delta` 计算总体指标变化。`paired` 统计可比部分与排除原因，`pairs` 列出逐项判定、分差和变更类型。仅同一任务、相同重复序号、两项版本均可核实且相同、双方均有有效评分的记录参与配对。覆盖率为配对数除以双方计划键的并集数。新增、缺失、版本不可核实或变更、无有效评分依次排除，每项仅计算一次。没有配对时不推断趋势。

重评与其原 Job 直接比较时，未入选项标为 `not_selected`。若重评范围小于原计划且双方计划键不同，`overall_delta` 各项为 null。仅评分版本变化且输入相同的原始证据另列为 `rule_changes`，分别统计两侧均有效的判定转移、平均分差和缺少有效判定的数量。它们不参与严格配对，不能据此归因于被测 Agent。

## 输出

默认只输出汇总指标和 `examples` 样例位置，无逐条路径、版本哈希和判定原文。加 `--details` 输出含 `tasks`、`trials` 及对比 `pairs` 的完整 JSON，不写文件。若需要保存，直接用 `--report`，在基线 Job 的 `reports/` 下新建独立目录，包含 `summary.json`、`report.md`、`report.html`。完整、部分和对比报告分别以 `job-`、`partial-`、`compare-` 开头。历史报告、证据与状态保持原样。

Markdown 和 HTML 中的证据链接使用相对 URL，中文、空格及 `#` 等字符会编码。基线与对照在不同盘符或不同网络共享上时，对照明细改为显示 Job 内的相对路径，可从对照 Job 根目录打开。证据链接不嵌入绝对文件地址。

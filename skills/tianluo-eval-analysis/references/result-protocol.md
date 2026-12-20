# Job 结果协议 1.x

分析以已落盘的 Trial 为准。Job 目录、相对路径及编号须一致，不依赖原任务包或运行态。分析不会读取或执行交付物和原生会话内容。

结果文件按 UTF-8 读取，支持 UTF-8 BOM 和 CRLF，也能读取 Windows PowerShell 5.1 默认重定向产生的带 BOM 的 UTF-16 JSON。任务名须可用作 Windows 文件名，同一计划中的任务名不能仅有大小写差异。结果目录内拒绝符号链接和 Windows 目录联接。旧归档中 `evidence_path` 的反斜杠会转为斜杠，并与该 Trial 的标准索引相对路径逐字核对。

| 文件 | 如何使用 |
|---|---|
| `manifest.json` | 读取协议版本、运行态及可选的 `runtime_version`、适配器版本 `adapter_version`、创建时间与任务列表。任务包含 `task_id`、`input_hash`、`eval_hash`、`snapshot_path`。 |
| `config.json` | `mode` 为 full 或 rejudge。每个任务的重复编号从 1 到 `repeat`。 |
| `status.json` | 核对 Job ID、当前状态和计划数。`planned` 等于任务数乘重复次数。 |
| `trials/<task_id>/<trial_id>/result.json` | 按 Task 和 `repeat_index` 对齐。仅 `phase=TERMINAL` 计为终态。仅 `outcome=COMPLETED` 可给出 pass/fail 和 0 至 1 的有限数值评分。 |
| 同目录 `metrics.json` | 可用耗时按秒记录。Token 用量按角色和指标分开统计。可选字段 `actual_models` 以角色名为键，值为模型名称数组。缺失值不计入样本。 |
| 同目录 `verifier/` | 若明细未提供原因，可从 `reward-details.json` 或重评时的 `insufficient-evidence.json` 补读原因。 |

## 单 Job

`summary.json` 的 `model` 只保留 `manifest.json` 中的配置模型 `model_config.model`。`actual_models` 按 `target`、`user`、`judge` 分别汇总本次 Job 已记录的实际模型并去重，保留各 Trial 的原始明细。重评只展示本次 Judge 的实际模型。旧归档和采集缺失的角色显示 N/A，不用配置值推断。

总体通过率以计划数为分母，有效通过率以有效判定数为分母。有效评估率和完成率的分母都是计划数。只对有效判定计算平均分。异常和取消不记业务失败。清理失败单列，不修改分数。P95 使用从小到大排序后第 `ceil(0.95 × 样本数)` 个值。无可用样本或分母为零时，JSON 为 null，文档显示 N/A。

历史重评按 `evidence_status` 区分 sufficient、insufficient 和 unknown。重评覆盖率为足够证据条数除以原计划数。记录为证据不足的任务没有业务判定。证据足够但评估发生技术异常时，重评覆盖率可高于有效评估率。

## 双 Job

`baseline` 与 `candidate` 保存两侧全量结果，`overall_delta` 计算总体指标变化。`paired` 统计可比部分与排除原因，`pairs` 列出逐项判定、分差和变更类型。仅同一任务、相同重复序号、两项版本均可核实且相同、双方均有有效评分的记录参与配对。覆盖率为配对数除以双方计划键的并集数。新增、缺失、版本不可核实或变更、无有效评分依次排除，每项仅计算一次。没有配对时不推断趋势。

## 输出

首份完整报告为基线 Job 目录下的 `reports/summary.json`、`reports/report.md`、`reports/report.html`。部分报告、重新分析和对比分别写入 `reports/partial-*`、`reports/reanalysis-*` 和 `reports/compare-*` 新目录。任务明细可链接到该条归档的 `target/evidence.json`。历史证据与状态保持原样。

Markdown 和 HTML 中的证据链接使用相对 URL，中文、空格及 `#` 等字符会编码。基线与对照在不同盘符或不同网络共享上时，对照明细改为显示 Job 内的相对路径，可从对照 Job 根目录打开。证据链接不嵌入绝对文件地址。

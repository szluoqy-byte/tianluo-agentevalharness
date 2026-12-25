# 运行需要归档的任务

纯对话试跑见 [Run](../SKILL.md)。文件交付、脚本、重复执行、计时、报告和重评使用 Job。每个 Job 内的 Agent 共用一种运行态，由 Run 自动识别。标识冲突时只保留用户指定的运行态，禁止猜测。仅含脚本的重评使用本机 Python。

## 选择运行态

需要排查识别问题时，在 Run 目录执行 `python3.11 scripts/run.py adapters`，查看 ID、识别条件和串行限制。标记为「匹配」只代表环境变量符合条件。用 `python3.11 scripts/run.py adapters <ID>` 查看该运行态的配置、权限和工作区要求。两个查询都不会连接服务或启动会话。

由宿主按需为本次命令设置环境变量。不要把令牌写入任务或命令。实际评测可能计费。若多个角色共享工作区，使用专用测试环境并确认工具权限。

## 启动

由 Agent 在项目目录运行。将 `RUN` 设为该 Skill 中 `scripts/run.py` 的绝对路径，`DATASET` 可指向数据集、整个 `tasks/` 或单条 `tasks/<任务名>`。只跑一条仍可引用同一数据集的共享资源。

```sh
python3.11 "$RUN" start --tasks "$DATASET"
```

Windows PowerShell 用原生 Python 3.11+，虚拟环境中可用 `python` 代替 `py -3`。在 PowerShell 5.1 中通过管道读取中文时，先将 `[Console]::OutputEncoding` 设为 `[System.Text.UTF8Encoding]::new($false)`。

```powershell
$Run = Join-Path $SkillDir 'scripts\run.py'
py -3 -X utf8 $Run start --tasks $Dataset
```

命令在前台执行。需要后台运行时用宿主的后台任务功能，保留工作目录和终端输出，收到完成通知后查看结果。启动时标准错误输出 `job_dir=绝对路径`，结束时标准输出为含 `job_dir` 的 UTF-8 JSON。不要因等待较久重发命令。

- 默认在当前目录的 `jobs/<job_id>/` 保存快照和结果。用 `--workspace` 指定其他已有目录。
- 每条执行一次，用 `--repeat` 增加次数。执行和评分并发默认分别为 10 和 5。共享业务环境可能互相影响时，先确认隔离方式，必要时加 `--target-concurrency 1 --judge-concurrency 1`。要求串行的适配器会等本试次清理完毕再启动下一条。
- `--target-timeout` 和 `--judge-timeout` 按秒覆盖任务时限。执行计时包含模拟用户和所有补答，不含排队。

## 任务选项

每条任务至少有 `instruction.md` 和一个评分入口。目录名是任务 ID。所有路径相对任务目录，不能越出数据集。只执行可信资产，原文件改动不影响已建立的快照。

可选 `task.toml` 只写需要调整的顶层字段。

| 字段 | 含义 |
|---|---|
| `max_user_replies` | 有非空 `user.md` 才启用模拟用户。最多补答 5 次，可指定正整数。最后一次也要等待 Target 回复。 |
| `target_timeout`、`judge_timeout`、`environment_timeout` | 执行、评分、每个环境脚本的超时秒数，默认 600、300、300。 |
| `judge_dir` | 评分目录，默认 `tests/`。如 `"../../shared/judges/receipt"`，目录中放 `judge.py` 或 `judge-skill/SKILL.md`。 |
| `prepare`、`cleanup` | 默认查找 `environment/` 下的同名脚本。缺省跳过，同阶段多个入口需显式指定相对路径。 |

环境脚本可用当前 Python 的 `.py`、PowerShell 的 `.ps1` 或 Bash 的 `.sh`。Windows 优先使用 pwsh，Windows PowerShell 5.1 的中文脚本需带 BOM。Bash 脚本使用 LF，Windows 可用 Git for Windows。

环境脚本在 `work/target/` 运行，提供 `TL_JOB_ID`、`TL_TASK_ID`、`TL_TRIAL_ID`、`TL_TASK_DIR`、`TL_WORK_DIR` 和 `TL_OUTPUT_DIR`。输出目录中的 `prepare.json`、`cleanup.json` 和同名日志由 Run 写入。归档交付物时跳过链接、特殊文件、`.git` 和各适配器声明的私有目录。

## 模拟用户如何答复

任务里的 `user.md` 用自然语言写明已知事实、什么时候回答和结束。模拟用户保持同一会话，首轮接收私有设定和起始问答，后续只接收新增的 Target 消息。默认只答所问。

| 模拟用户输出 | Run 的处理 |
|---|---|
| 普通正文，如 `小王，优先级 P2。` | 直接原样发给 Target。可以换行，一次答复只计一次补答。 |
| 单独的 `@stop` | 结束对话，不向 Target 转发。若 Target 因宿主弹框提问被中断，未获答复时记执行异常，不判分。 |
| `@correct 1 负责人应该是小王。` | 校验并消耗第 1 条主动纠错授权，只转发正文，计一次补答。 |

主动纠错须在任务 `user.md` 中另起一行写 `@correct 触发条件和允许公开的答复`。模拟用户判断触发条件，Run 按出现顺序从 1 开始核对编号，每条授权限一次，次数随检查点恢复。

首个独立词为 `@stop` 或 `@correct` 时按控制指令解析。空白答复、格式错误的控制指令、未授权或重复纠错均记 `EXECUTION_ERROR`，不转发。其他文本直接公开，旧的 `reply`、`stop` 和 `correct` 均按正文处理。Run 不再额外请求格式确认。

## 谁做最终判定

Run 在快照中按每条任务的 `judge_dir` 选择评分入口。显式指定目录后不会回退到本地 `tests/`。入口名称大小写须完全一致。若两个入口都不存在，任务校验失败。两种方式可以混跑，共用 `--judge-concurrency` 和 `judge_timeout`（可由 `--judge-timeout` 覆盖）。`work/judge/eval-context.json` 提供证据副本和输出目录的绝对路径。

- **有 `judge.py`**　脚本优先，无需 `SKILL.md`。Run 在 `work/judge/` 用当前 Python 执行评分副本 `tests/judge.py`，唯一参数为上下文文件的绝对路径。脚本拥有最终判分权，不创建 Judge 会话。成功退出后只读 `output/reward.json`。超时、非零退出或结果缺失、无效均记 `EVALUATION_ERROR`，不补判。
- **无 `judge.py`**　Run 将 `judge-skill/` 复制到宿主的技能目录，以 `tl-judge-<会话 ID 的 32 位十六进制串>` 作为副本目录名和 `SKILL.md` 的 `name`。恢复沿用本次名称，重复执行、重评各用新名称。用例原件、快照和评分资产哈希不受临时名称影响。

Judge Agent 用原生 Skill 工具按临时名称加载规则，按需在宿主权限内运行本 Skill 的 `scripts/extract.py` 等辅助脚本，直接回复评分 JSON，无需写评分文件。Run 按同一名称核实加载回执并校验回复。仅出现在可用名单中、只用 Read 读取文件、加载其他名称或回复无效均记 `EVALUATION_ERROR`。

Run 会从环境脚本和 `judge.py` 的进程环境中移除所有适配器声明的敏感变量。这些脚本以本机用户权限运行，仍能访问本机文件和其他变量，请用独立测试账号。

## 评分 JSON 协议

`judge.py` 写入的 `output/reward.json` 和 Judge Agent 的最终回复都应只包含一个 JSON 对象。可以换行，不能加代码围栏或额外说明。旧的单行文本格式（如 `pass 1 正确`）会导致评分异常。

```json
{
  "verdict": "fail",
  "reward": 0.75,
  "reason": "短信把 14:00 延至 16:00 写成了 16:00 提前至 14:00。",
  "judge_metrics": {
    "format_correct": 1,
    "time_accuracy": 0,
    "guidance_completeness": 1,
    "char_count": 63
  }
}
```

- 必填 `verdict`（`pass` 或 `fail`）、`reward`（0–1 的有限数值）和 `reason`（非空判定依据）。判定、总分和指标的关系由用例决定。Run 不按指标平均或加权，也不根据分数推断是否通过。
- 可选的 `judge_metrics` 由 `judge.py` 或 `judge-skill/SKILL.md` 直接定义，无需注册。名称为非空且不全为空白的唯一字符串，值为有限整数或小数，可以超出 0–1。布尔指标用 0 或 1。字符串、布尔值、`null`、数组和嵌套对象均不能作为指标值。
- 示例中的 `char_count` 只记录字数。没有测量的指标直接省略。Run 把已返回的指标原样保存在当前试次 `result.json` 的 `judge_metrics` 中，与耗时、Token 等运行指标 `metrics` 分开。重评只保存本次返回的指标。未提供 `judge_metrics` 时不会添加该字段。
- 重复键、非法指标或其他评分格式错误会使整条评分记为 `EVALUATION_ERROR`，不保留业务判定、分数或部分指标。
- 确认未交付按业务规则评分。必要证据采集失败导致无法判断时，两条路径都只返回 `{"insufficient":"具体缺口"}`。完整评测记 `EVALUATION_ERROR`，重评记 `INSUFFICIENT_EVIDENCE`，均不补零。

## 查询、取消、恢复和重评

将 `JOB` 设为已有 Job 的路径。以下命令按需单独执行，PowerShell 中把 `python3.11 "$RUN"` 换为 `py -3 -X utf8 $Run`。

| 操作 | 命令 |
|---|---|
| 只查进度 | `python3.11 "$RUN" status --job "$JOB"` |
| 请求停止 | `python3.11 "$RUN" cancel --job "$JOB"` |
| 继续中断的 Job | `python3.11 "$RUN" resume --job "$JOB"` |
| 按原规则重评 | `python3.11 "$RUN" rejudge --job "$JOB"` |
| 按新规则全量重评 | `python3.11 "$RUN" rejudge --job "$JOB" --tasks "$DATASET"` |
| 只重评评分资产变化项 | `python3.11 "$RUN" rejudge --job "$JOB" --tasks "$DATASET" --changed` |

取消后核对终态。若执行进程已退出，恢复后继续取消。恢复会检查写锁、快照、原运行态和会话，沿用截止时间。已结束的 Job 直接返回。遇到 `RECOVERY_REQUIRED` 时，先看 `blocked` 和对应试次的回执。未确认原轮次、环境脚本退出或会话停止时，保留工作目录，不重发、不擅自清理。

重评要求原 Job 已结束。指定的任务集必须保留相同任务 ID。沿用旧证据与重复次数，按本次快照评分，不重跑 Target、模拟用户或环境脚本。选中任务全为脚本评分时，运行态记作 `local-python`，无需连接模型宿主。重新统计用 Analysis。

默认全量。仅当用户限定变化项时用 `--changed`。按 `eval_hash` 比较实际提供给评分方的文件。脚本模式使用评分目录中除 `judge-skill/` 外的文件，Agent 模式仅使用 `judge-skill/`。两种方式都计入任务 `solution/` 和 `shared/references/`。修改闲置的 Judge Skill 不会触发脚本重评。改题面不会重跑 Target。无变化时返回 `NO_CHANGES`，不建 Job、不连接运行态。有变化时新 Job 只保留入选任务，`planned` 是本次试次数，`parent_planned` 是原计划数。换宿主、模型或重试评分异常不属于规则变化，应使用全量重评。

## 查证

命令返回的状态与 `status.json` 一致。`terminal/planned` 表示进度，`result_counts` 只统计已结束试次的 pass、fail 和各类异常或取消，`cleanup_failures` 单列清理失败数。`FINISHED` 只表示全部试次结束。需要细查时看 `manifest.json` 的计划、运行态、版本和配置模型，按 `trials/<任务名>/trial-001/` 定位试次。

- `manifest.json` 中每条任务的 `grading_mode` 为 `script` 或 `judge`。试次进入评分后，`result.json` 记录该字段、判定、原因、异常和清理状态。`metrics.actual_models` 只列实际使用的模型。
- 脚本评分查试次下的 `judge.log`、退出回执 `judge.json` 和 `work/judge/output/reward.json`。恢复时，已记录启动意图的脚本必须有匹配的退出回执。无法确认时保留现场，不重复执行。
- `target/` 包含原始请求、公开回复、多轮对话、交付物和证据索引。`<角色>/session/turn-*/` 保存各轮本地记录。模拟用户会话和 `checkpoint.json` 含私有信息，不公开分发。
- 用户需要报告或批量统计时，由宿主调用独立的 `tianluo-eval-analysis`，只发布实际返回的路径。

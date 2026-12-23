# 运行需要归档的任务

纯对话试跑见 [Run](../SKILL.md)。文件交付、脚本、重复执行、计时、报告和重评使用 Job。每个 Job 只用一种运行态。运行态由 Run 自动识别。标识冲突时只保留用户指定的运行态，禁止猜测。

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

每条至少有 `instruction.md` 和 `tests/eval-skill/SKILL.md`。目录名是任务 ID。所有路径相对任务目录，不能越出数据集。只执行可信资产，原文件改动不影响已建立的快照。

可选 `task.toml` 只写需要调整的顶层字段。

| 字段 | 含义 |
|---|---|
| `max_user_replies` | 有非空 `user.md` 才启用模拟用户。最多补答 5 次，可指定正整数。最后一次也要等待 Target 回复。 |
| `target_timeout`、`judge_timeout`、`environment_timeout` | 执行、评分、每个环境脚本的超时秒数，默认 600、300、300。 |
| `eval_skill` | 如 `"../../shared/eval-skills/grade-receipt"`。 |
| `prepare`、`cleanup` | 默认查找 `environment/` 下的同名脚本。缺省跳过，同阶段多个入口需显式指定相对路径。 |

环境脚本可用当前 Python 的 `.py`、PowerShell 的 `.ps1` 或 Bash 的 `.sh`。Windows 优先使用 pwsh，Windows PowerShell 5.1 的中文脚本需带 BOM。Bash 脚本使用 LF，Windows 可用 Git for Windows。

环境脚本在 `work/target/` 运行，提供 `TL_JOB_ID`、`TL_TASK_ID`、`TL_TRIAL_ID`、`TL_TASK_DIR`、`TL_WORK_DIR` 和 `TL_OUTPUT_DIR`。输出目录中的 `prepare.json`、`cleanup.json` 和同名日志由 Run 写入。Run 会从环境脚本中移除所有适配器声明的敏感变量。归档交付物时跳过链接、特殊文件、`.git` 和各适配器声明的私有目录。脚本仍能访问本机文件和其他变量，请用独立测试账号。

模拟用户保持同一会话，首轮接收私有设定和起始问答，后续只发新增的 Target 消息。默认只答所问。仅 `user.md` 中独立的 `@correct 触发条件和答复` 行允许主动纠错。模拟用户判断条件，Run 核对授权编号，每行限一次，次数随检查点恢复。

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

重评要求原 Job 已结束。指定的任务集必须保留相同任务 ID。沿用旧证据与重复次数，只启动 Judge。重新统计用 Analysis。

默认全量。仅当用户限定变化项时用 `--changed`。按 `eval_hash` 比较生效的评分 Skill、评分脚本、任务 `solution/` 和 `shared/references/`。改题面不会重跑 Target。无变化时返回 `NO_CHANGES`，不建 Job、不连接运行态。有变化时新 Job 只保留入选任务，`planned` 是本次试次数，`parent_planned` 是原计划数。换宿主、模型或重试评分异常不属于规则变化，应使用全量重评。

## 查证

Run 自动保存进度、会话、证据和评分。Target 只完成原题，模拟用户只需补答或结束。Judge 通过宿主的 Skill 工具加载指定评估器，按 `work/judge/eval-context.json` 核实证据。

- 语义和混合评分只回复一行判定、分数和关键依据。Run 校验后写入 `result.json`，无需 Judge 另写文件、列证据路径或转抄脚本输出。
- Eval Skill 内的 `scripts/check.py` 是纯脚本评分入口。由 Judge 按 Skill 说明调用，Run 只采信脚本写出的 `work/judge/output/reward.json`。取证脚本使用其他名称，如 `scripts/extract.py`。
- 可用名单无法证明实际调用。评分缺失、格式无效或无法核实 Skill 加载时记 `EVALUATION_ERROR`，保留证据供重评。确认未交付按业务规则评分。必要证据采集失败时仅说明缺口，完整评测记评估异常，历史重评记证据不足，均不补零。

命令返回的状态与 `status.json` 一致。`terminal/planned` 表示进度，`result_counts` 只统计已结束试次的 pass、fail 和各类异常或取消，`cleanup_failures` 单列清理失败数。`FINISHED` 只表示全部试次结束。需要细查时看 `manifest.json` 的计划、运行态、版本和配置模型，按 `trials/<任务名>/trial-001/` 定位试次。

- `result.json` 给出判定、原因、异常和清理状态。`metrics.actual_models` 列出各角色实际使用的模型。重评只记录本次 Judge。
- `target/` 包含原始请求、公开回复、多轮对话、交付物和证据索引。`<角色>/session/turn-*/` 保存各轮本地记录。模拟用户会话和 `checkpoint.json` 含私有信息，不公开分发。
- 用户需要报告或批量统计时，由宿主调用独立的 `tianluo-eval-analysis`，只发布实际返回的路径。

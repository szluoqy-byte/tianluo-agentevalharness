# 运行手册

## 新建评测

一个 Job 使用同一运行态。使用 [OpenCode](opencode.md) 时绑定本机服务，使用 [Claude Code](claude-code.md) 时由本机 CLI 启动会话。两者共用以下命令。

在调用工作区执行。`RUN` 为本 Skill 内 `scripts/run.py` 绝对路径，`DATASET` 为数据集根目录或其 `tasks/` 子目录。

```sh
python3.11 "$RUN" start --workspace "$PWD" --tasks "$DATASET" \
  --target-concurrency 10 --judge-concurrency 5 --repeat 1
```

上述值均为默认值。可在命令行用 `--target-timeout`、`--judge-timeout` 指定秒数，覆盖各 Task 的阶段时限。添加 `--foreground` 可等到评测和报告处理结束。省略时后台进程独立运行，OpenCode 服务须保持在线，Claude Code 需保留原 CLI、配置和会话目录。标识不一致、无运行态、歧义、无效资产均报错。

每条 Task 需要 `task.toml`、`instruction.md` 和 `tests/eval-skill/SKILL.md`，也可以用 `[tianluo].eval_skill` 指向同一数据集内的其他 Skill。引用相对 Task 目录。启动固定快照，后续修改原文件不影响该次运行。所有本地文件及运行态记录按可信内容处理。使用独立测试账号和可清理的环境，不要在资产中包含凭据。

- `[agent].timeout_sec` 和 `[verifier].timeout_sec` 默认分别为 600 秒、300 秒，不含排队。执行阶段含用户交互，不逐次重置。
- `environment/prepare.sh`、`environment/cleanup.sh` 缺省跳过。可在 `[tianluo.environment]` 用 `prepare`、`cleanup` 引用 .sh 或 .py 文件，`timeout_sec` 默认 300。脚本按参数列表执行，工作目录为 Trial 的 `work/`。使用 `TL_JOB_ID`、`TL_TASK_ID`、`TL_TRIAL_ID`、`TL_TASK_DIR`、`TL_WORK_DIR`、`TL_OUTPUT_DIR` 定位文件和日志。
- `user.md` 存在即启用多轮，空文件报错。首条指令原样下发，模拟用户只答追问，仅在有明确授权时才允许主动纠正。默认最多补答 5 次，在 `[tianluo]` 下配置正整数 `max_user_replies`。最后一次回复后仍等待 Target 处理。模拟用户的语义判断由模型完成，需抽查归档对话。

## 控制现有 Job

把 `JOB` 设为启动时返回的 `job_dir`，按目的选择一条命令。只看进度时执行查询即可，不会发起模型请求。

```sh
python3.11 "$RUN" status --job "$JOB"
```

### 取消执行

仅在希望停止该 Job 时执行。命令会持久化取消请求。worker 停止发起新会话，核实在途会话已停止并保留已提交评分。再次查询确认终态。若 worker 已退出，恢复后继续取消。

```sh
python3.11 "$RUN" cancel --job "$JOB"
```

### 恢复执行

先确认原运行态和工作目录可用，查看下表核对中断位置。恢复可能继续调用模型并产生费用。

```sh
python3.11 "$RUN" resume --job "$JOB"
```

`resume` 绑定原运行态并检查锁、快照与每条结果。完成项跳过，已归档项接续评估。若对话或评估中断，按原工作目录、会话 ID 及消息标识核实最后一条提交，沿用原执行截止时间。已经确认的回复不会重发。未确认停止、创建结果不明、环境脚本中断时可能仍保持 `RECOVERY_REQUIRED`，按 `blocked` 列表检查会话、日志和外部状态。未核实前不要清理或反复重跑。

### 历史重评

仅在需要重新打分时执行，会为证据可用的条目调用 Judge，可能产生费用。若只想重新统计，请用 Analysis 离线分析原 Job。

```sh
python3.11 "$RUN" rejudge --job "$JOB" --tasks "$DATASET"
```

`rejudge` 新建 Job，沿用原计划和原对话。省略 `--tasks` 使用旧快照，提供新数据集须保留相同 Task ID 集合。不重跑 Target、模拟用户或环境。证据不够的条目标记 `INSUFFICIENT_EVIDENCE`，不补零。需要复现当时执行结果时应妥善保管原始证据。

## 中断后如何判断能否继续

| 状态 | 恢复动作 |
|---|---|
| 会话创建回执丢失 | 按请求标识、角色和工作目录查找唯一会话，没有唯一匹配时暂停 |
| 普通消息已提交 | 核对原会话的最新用户消息，确认后继续等待结果，不另发一次 |
| 原生问题的回答缺回执 | 保留待核实状态。问题从队列消失不能证明答案已接收，可核查后取消该 Job |
| 环境脚本中断 | 查验退出记录。没有记录时保留环境，请先人工核实，不自动重复执行 |
| 已完成评分 | 按持久化阶段处理清理和终态，未发生后续变化的终态结果不重跑 |

OpenCode 仅对只读请求遇到超时、断连、响应不完整或 HTTP 408/502/503/504 时做最多 2 次重试，分别等待 0.25 和 0.5 秒。恢复时可短暂轮询消息是否已经可见。创建会话、提交指令、回填答案和环境脚本都不自动重试。未保存新式回执的旧版在途 Job 可能需要人工核实。后台诊断查看 `worker.log`。

## 结果与诊断

输出位于 `<workspace>/jobs/<job_id>/`，含 `config.json`、`manifest.json`、`status.json`、`snapshot/`、`trials/` 和可选的 `reports/`。Trial 在 `trials/<task_id>/trial-001/` 等目录下。`target/` 保存公开回复、对话、交付物、原生记录与索引。`user/` 的原生记录和私有 `checkpoint.json` 可能包含用户原则，不要当作公开报告分发。

核对模型时先看 Job 的 `manifest.json`。其中 `runtime_type`、`runtime_version`、`adapter_version` 和 `model_config.model` 分别记录启动时的运行态、运行态版本、适配器版本和配置模型。每个 Trial 的 `metrics.json` 用 `actual_models` 按 `target`、`user`、`judge` 列出原生会话报告的模型。同一角色可能有多个模型。重评只记录新运行的 Judge。没有记录时保留未知，旧 Job 不会自动回填。

Run 从准备和清理脚本的环境中移除所有已安装适配器声明的凭证变量，归档交付物时跳过 `.git` 和各适配器声明的私有目录。其他环境变量和本机文件仍可能被脚本访问。详见[适配器声明](adapters.md)。

Judge 通过指定 Skill 在独立工作区读取 `eval-context.json`，把 `reward.json` 和 `reward-details.json` 写入 `output_dir`，由 Run 归档到 `verifier/`。业务判定以 Skill 给出的 `pass/fail` 为准。`reward` 为 0–1 有限数值。无输出、非法 JSON、判定或原因缺失均为评估异常。重评遇到无法核实的必要证据，可仅写 `insufficient-evidence.json`，含非空 `reason`。

`FINISHED` 表示所有 Trial 已落盘。后台状态可能先更新为 `FINISHED` 再完成报告。仅在 `report_state=generated` 时发布报告路径。若同级未安装 `tianluo-eval-analysis`，状态为 `unavailable`，用户仍可独立调用 Analysis 生成报告。`error` 时查看 `analysis.log`。单独重分析不会启动会话。

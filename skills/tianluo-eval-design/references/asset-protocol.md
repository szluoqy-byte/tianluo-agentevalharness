# 生成新评测集

调用下面的脚本前，将技能根目录和新数据集目录替换为绝对路径。脚本从标准输入读取 JSON 数组，输出位置必须尚不存在。数组由设计者根据已澄清的业务事实编写。样例仅示范格式。

```sh
python3.11 "/技能根目录/scripts/create.py" --out "/调用工作空间/新评测集" <<'JSON'
[
  {
    "task_id": "reply-001",
    "instruction": "请将三条未读通知与两条未读通知合计，仅回复十进制数字。",
    "rubric": "从 response.json 的 text 读取最终回复。仅去掉首尾空白后恰好等于 5 得 1 分并通过，否则得 0 分且不通过。"
  },
  {
    "task_id": "owner-001",
    "instruction": "请向我核实工单负责人，并回复负责人姓名。",
    "user": "只在问我负责人时回答小王。其他信息我不知道。对方告知最终姓名时结束，不主动纠正。",
    "max_user_replies": 5,
    "rubric": "在 conversation.json 中看到 Target 询问负责人且用户回答小王，并且最终回复准确报出小王时得 1 分并通过。缺任一项得 0 分且不通过。"
  }
]
JSON
```

生成器将 `instruction` 原文写入 `tasks/<task_id>/instruction.md`，将 `rubric` 写入 `tests/eval-skill/SKILL.md`，并生成 `task.toml`。可选 `user` 写入同级 `user.md`。仅有此文件时启用模拟用户，空白文件非法。初始指令不计次数，一次补答多项也只算一次，主动纠正计一次，默认最多补答 5 次。上限可以用正整数 `max_user_replies` 调整。最后一次答复仍交给同一 Target 处理。所有轮次共用执行超时。

## 可选资产

- `task.toml` 中 `[agent].timeout_sec` 与 `[verifier].timeout_sec` 默认为 600 和 300。可为新建任务调整。
- 默认脚本是 `environment/prepare.sh` 和 `environment/cleanup.sh`。两者均可省略。需要 Python 入口时在 `[tianluo.environment]` 显式写相对路径。环境脚本在 Trial 工作目录运行，可使用 `TL_TASK_DIR`、`TL_WORK_DIR`、`TL_OUTPUT_DIR`、`TL_JOB_ID`、`TL_TASK_ID` 和 `TL_TRIAL_ID`。不要依赖安装路径、仓库或其他 Skill。
- 共用评估器时，在 Dataset 的 `shared/eval-skills/<name>/` 中放置唯一生效的评估器，新建任务不再保留闲置的本地副本。公共资源相对 Task 目录引用，不能越出 Dataset。示例中的字段应合并到已有的 TOML 表，不重复声明同一张表。

```toml
[tianluo]
eval_skill = "../../shared/eval-skills/grade-receipt"

[tianluo.environment]
prepare = "../../shared/environment/scripts/prepare.py"
cleanup = "../../shared/environment/scripts/cleanup.py"
timeout_sec = 300
```

优先将脚本和参考资料放进评估器自己的 `scripts/` 和 `references/`。使用 Task 的 `solution/` 或 Dataset 的 `shared/references/` 时，通过 `eval-context.json` 的可选字段 `solution_path` 或 `shared_references_path` 读取。所有评估均经独立 Judge 加载指定 Eval Skill。纯脚本判定时，指示 Judge 执行该脚本并保留原始输出，不得由模型改分。混合判定时，在 Skill 内明确脚本结果和语义判定的组合规则。

# 创建评测任务

## 直接写一条任务

在工作空间新建数据集，在 `tasks/<task_id>/` 下写两个 UTF-8 文件。

- `instruction.md` 保存第一次发给 Target 的请求原文。
- `tests/eval-skill/SKILL.md` 套用[评估模板](../assets/eval-skill.md.in)。把 `{{eval_name}}` 换成简短技能名，如 `grade-owner`，把 `{{rubric}}` 换成可核验的业务规则和分值。保留 YAML 头。技能名不超过 64 位，仅用小写字母、数字和分隔单词的单个连字符。

纯对话任务用「首条请求、公开问答、最终回复」描述验收条件。同一份规则可直接判读对话，也可核对 Job 证据。确实要查文件、运行脚本或访问外部状态时，写清依赖。Run 负责记录评分，无需在每条任务中重复定义输出格式。

需要模拟用户时再写 `user.md`，空白文件非法。多轮默认最多补答 5 次，首条指令不计，合并答复或主动纠正各计一次。最后一次答复仍交给同一 Target。Job 中所有轮次共用执行超时。

默认只回答实际追问。允许主动纠错时，另起一行写 `@correct 对方报错负责人时，提醒负责人是小王。`。每行授权一次，按出现顺序编号。模拟用户判断触发条件，Run 在完整 Job 中校验编号和剩余次数。只把公开答复交给 Target。

目录名就是任务 ID。文件名和 ID 须兼容 [Windows 命名规则](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)，忽略大小写后仍唯一。避开设备名（包括 `NUL.txt`）、末尾空格或句点。

## 批量生成

自行将已确认的任务整理成数组，例如 `cases.json`。脚本把 `instruction`、`rubric` 和可选 `user` 写入上述文件，指定 `max_user_replies` 时才生成 `task.toml`。

```json
[
  {
    "task_id": "reply-001",
    "instruction": "请将三条未读通知与两条未读通知合计，仅回复十进制数字。",
    "rubric": "最终回复去掉首尾空白后恰好等于 5 得 1 分并通过，否则得 0 分且不通过。"
  },
  {
    "task_id": "owner-001",
    "instruction": "请向我核实工单负责人，并回复负责人姓名。",
    "user": "只在问我负责人时回答小王。其他信息我不知道。对方告知最终姓名时结束，不主动纠正。",
    "max_user_replies": 3,
    "rubric": "公开对话中 Target 询问负责人且用户回答小王，并且最终回复准确报出小王时得 1 分并通过。缺任一项得 0 分且不通过。"
  }
]
```

用 Python 3.11+ 运行本 Skill 内的脚本，输出目录必须尚不存在。支持 UTF-8、带 BOM 的 UTF-8 或 UTF-16。省略 `--input` 时读取标准输入。在 Windows PowerShell 中优先用文件传入中文。把 `$SkillDir` 或 `$SKILL_DIR` 设为本 Skill 的目录。

```powershell
py -3 -X utf8 (Join-Path $SkillDir 'scripts\create.py') --input '.\cases.json' --out '.\新评测集'
```

```sh
python3.11 -X utf8 "$SKILL_DIR/scripts/create.py" --input cases.json --out "新评测集"
```

## 需要配置时

仅在需要覆盖默认值时写 `task.toml`。下例的顶层字段均可省略。超时以秒计，执行、评分和每个环境脚本的默认值依次为 600、300、300。仅多轮任务使用正整数补答上限。

```toml
max_user_replies = 3
target_timeout = 120
judge_timeout = 90
environment_timeout = 60
eval_skill = "../../shared/eval-skills/grade-receipt"
prepare = "../../shared/environment/scripts/prepare.py"
cleanup = "../../shared/environment/scripts/cleanup.py"
```

所有引用相对任务目录，不能越出数据集。建议用 `/`，反斜杠路径用 TOML 单引号。使用共享评估器时移除本次新建任务的闲置本地副本。任务文本支持 UTF-8（可带 BOM）和 LF、CRLF。快照按原始字节校验。

- 环境脚本默认在 `environment/` 查找 `prepare` 和 `cleanup`，支持 `.py`、`.ps1`、`.sh`。同一阶段有多个候选时显式指定。跨平台优先用 Python。含中文的 PowerShell 5.1 脚本保存为带 BOM 的 UTF-8，Bash 脚本使用 LF。
- 环境脚本在 Trial 工作目录运行，可使用 `TL_TASK_DIR`、`TL_WORK_DIR`、`TL_OUTPUT_DIR`、`TL_JOB_ID`、`TL_TASK_ID` 和 `TL_TRIAL_ID`。不依赖仓库或其他 Skill。
- 评分脚本和参考材料优先放进评估器的 `scripts/` 和 `references/`。任务的 `solution/` 和数据集的 `shared/references/` 可通过 `eval-context.json` 的 `solution_path` 和 `shared_references_path` 读取。

## 需要脚本时

由 Judge 用原生工具加载 Eval Skill，按其中的说明在宿主权限内运行脚本，参数为本次 `eval-context.json` 路径。路径含空格时完整引用。

- **脚本直接给分**　使用保留入口 `scripts/check.py`。脚本向 `output_dir/reward.json` 写入 `verdict`（pass 或 fail）、`reward`（0 到 1）和非空 `reason`。必要证据采集失败时仅写 `{"insufficient":"具体缺口"}`。Judge 不补写或改分。
- **脚本提取事实，Judge 判分**　取证脚本另取名，如 `scripts/extract.py`。写清事实与语义判断如何合成分数。Judge 直接回复结论，无需转抄脚本结果。

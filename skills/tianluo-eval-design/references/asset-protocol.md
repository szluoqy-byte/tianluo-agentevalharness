# 创建评测任务

## 直接写一条任务

在工作空间新建数据集，在 `tasks/<task_id>/instruction.md` 中保存第一次发给 Target 的请求原文。再用 UTF-8 写一个评分入口。

- **脚本判分**　写 `tests/judge.py`，按下文约定读取证据并写出最终结果。无需额外的 Markdown 规则。
- **Agent 判分**　写 `tests/judge-skill/SKILL.md`，可套用 [Judge Skill 模板](../assets/judge-skill.md.in)。把 `{{judge_skill_name}}` 换成简短技能名，如 `grade-owner`，把 `{{rubric}}` 换成可核验的业务规则和分值。保留 YAML 头。技能名不超过 64 位，仅用小写字母、数字和分隔单词的单个连字符。

纯对话任务用「首条请求、公开问答、最终回复」描述验收条件。同一份规则可直接判读对话，也可核对 Job 证据。确实要查文件、运行脚本或访问外部状态时，写清依赖。Run 负责记录评分，无需在每条任务中重复定义输出格式。

需要模拟用户时再写 `user.md`，空白文件非法。多轮默认最多补答 5 次，首条指令不计，合并答复或主动纠正各计一次。最后一次答复仍交给同一 Target。Job 中所有轮次共用执行超时。

默认只回答实际追问。允许主动纠错时，另起一行写 `@correct 对方报错负责人时，提醒负责人是小王。`。每行授权一次，按出现顺序编号。模拟用户判断触发条件，Run 在完整 Job 中校验编号和剩余次数。只把公开答复交给 Target。

目录名就是任务 ID。文件名和 ID 须兼容 [Windows 命名规则](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)，忽略大小写后仍唯一。避开设备名（包括 `NUL.txt`）、末尾空格或句点。

## 批量生成

将已确认的 Agent 判分任务整理成数组，例如 `cases.json`。脚本把 `instruction`、`rubric` 和可选 `user` 分别写入 `instruction.md`、`tests/judge-skill/SKILL.md` 和 `user.md`，指定 `max_user_replies` 时才生成 `task.toml`。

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
judge_dir = "../../shared/judges/receipt"
prepare = "../../shared/environment/scripts/prepare.py"
cleanup = "../../shared/environment/scripts/cleanup.py"
```

所有引用相对任务目录，不能越出数据集。建议用 `/`，反斜杠路径用 TOML 单引号。使用共享评估器时移除本次新建任务的闲置本地副本。任务文本支持 UTF-8（可带 BOM）和 LF、CRLF。快照按原始字节校验。

- 环境脚本默认在 `environment/` 查找 `prepare` 和 `cleanup`，支持 `.py`、`.ps1`、`.sh`。同一阶段有多个候选时显式指定。跨平台优先用 Python。含中文的 PowerShell 5.1 脚本保存为带 BOM 的 UTF-8，Bash 脚本使用 LF。
- 环境脚本在 Trial 工作目录运行，可使用 `TL_TASK_DIR`、`TL_WORK_DIR`、`TL_OUTPUT_DIR`、`TL_JOB_ID`、`TL_TASK_ID` 和 `TL_TRIAL_ID`。不依赖仓库或其他 Skill。
- `judge_dir` 指向整个评分目录，默认是本任务的 `tests/`。上例对应 `shared/judges/receipt/judge.py` 或 `shared/judges/receipt/judge-skill/SKILL.md`。显式引用后只检查这个目录。
- 任务的 `solution/` 和数据集的 `shared/references/` 可通过 `eval-context.json` 的 `solution_path` 和 `shared_references_path` 读取。

## 需要脚本时

评分目录根部的 `judge.py` 是保留入口，大小写须完全一致。两个入口并存时脚本优先，Review 提示 `judge-skill/` 未生效。两者均缺失时任务无效。

- **脚本直接给分**　Run 在 `work/judge/` 用本机 Python 执行 `tests/judge.py`，唯一参数是 `eval-context.json` 的绝对路径。把依赖放在 `judge.py` 旁，用 `__file__` 定位。Run 不复制闲置的 `judge-skill/` 到脚本工作目录。脚本读取 `response_path`、`artifacts_path`、可选的 `conversation_path` 等证据，向 `output_dir/reward.json` 写入 `verdict`（pass 或 fail）、`reward`（0 到 1）和非空 `reason`。必要证据采集失败时仅写 `{"insufficient":"具体缺口"}`。业务失败也应正常退出。非零退出或输出无效会导致评分异常，不启动 Judge Agent。
- **Agent 判分**　不同任务的 Skill 可以同名。完整 Job 会为每个 Judge 会话的副本分配临时名称。把取证脚本和参考资料放在 `judge-skill/scripts/` 和 `judge-skill/references/`，在规则里用相对本 Skill 目录的路径，如 `scripts/extract.py`，避免写死安装目录或技能名。Judge Agent 原生加载 Judge Skill，按需在宿主权限内调用辅助脚本。写清参数、提取的事实与语义判断如何合成分数。Judge Agent 直接回复结论，无需转抄脚本结果。

# 生成新评测集

调用下面的脚本前，将技能根目录和新数据集目录替换为实际路径。脚本可从 JSON 文件或标准输入读取任务数组，输出目录必须尚不存在。数组由设计者根据已澄清的业务事实编写。样例仅示范格式。

### Windows PowerShell

将 `$SkillDir` 设为当前 Skill 的实际安装目录。若使用已激活的 Python 3.11+ 虚拟环境，将 `py -3` 替换为 `python`。以下命令通过临时文件传入 JSON，支持中文及空格路径。生成器接受 UTF-8、含 BOM 的 UTF-8 和 Windows PowerShell 常用的带 BOM 的 UTF-16 输入。生成的任务文件为 UTF-8。

```powershell
$Cases = New-TemporaryFile
try {
    $Json = @'
[
  {
    "task_id": "reply-001",
    "instruction": "请将三条未读通知与两条未读通知合计，仅回复十进制数字。",
    "rubric": "读取 response.json 的 text。仅去掉首尾空白后恰好等于 5 得 1 分并通过，否则得 0 分且不通过。"
  }
]
'@
    Set-Content -LiteralPath $Cases.FullName -Value $Json -Encoding UTF8 -ErrorAction Stop
    py -3 -X utf8 (Join-Path $SkillDir 'scripts\create.py') --input $Cases.FullName --out '.\新评测集'
    if ($LASTEXITCODE -ne 0) { throw '生成评测集失败' }
} finally {
    Remove-Item -LiteralPath $Cases.FullName
}
```

### macOS 和 Linux

```sh
python3.11 -X utf8 "/技能根目录/scripts/create.py" --out "/调用工作空间/新评测集" <<'JSON'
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

- 使用可移植的单层任务 ID，文件、目录和任务 ID 在各自范围内应忽略大小写后仍唯一。避免 Windows 保留字符、设备名（包括附扩展名的 `NUL.txt` 等）和以空格或句点结尾的名称。详见 [Windows 命名规则](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)。
- `task.toml`、指令、模拟用户和 Eval Skill 支持 UTF-8（可带 BOM）及 LF、CRLF。相对引用建议用 `/`。反斜杠形式请用 TOML 单引号，例如 `prepare = 'environment\prepare.ps1'`。不要使用盘符、UNC 路径、绝对路径或越界引用。快照按文件原始字节校验，移动快照时保留换行和编码。
- `task.toml` 中 `[agent].timeout_sec` 与 `[verifier].timeout_sec` 默认为 600 和 300。可为新建任务调整。
- 在 `environment/` 中放置可选的 `prepare` 和 `cleanup` 脚本。每个阶段支持 `.py`、`.ps1` 或 `.sh`。若同一阶段有多个候选，在 `[tianluo.environment]` 中显式指定相对路径。跨平台优先使用 Python。含中文的 `.ps1` 兼容 Windows PowerShell 5.1 时保存为带 BOM 的 UTF-8，参见 [PowerShell 编码说明](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_character_encoding)。`.sh` 使用 LF 并确保已安装 Bash。
- 环境脚本在 Trial 工作目录运行，可使用 `TL_TASK_DIR`、`TL_WORK_DIR`、`TL_OUTPUT_DIR`、`TL_JOB_ID`、`TL_TASK_ID` 和 `TL_TRIAL_ID`。PowerShell 中用 `$env:TL_WORK_DIR` 读取，配合 `Join-Path` 构造路径。不要依赖安装路径、仓库或其他 Skill。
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

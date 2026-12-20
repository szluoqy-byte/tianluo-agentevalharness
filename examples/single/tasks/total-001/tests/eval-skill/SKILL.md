---
name: grade-sum
description: 运行随附脚本，核对单轮求和任务的最终回复并保存评分。
---

# 求和验收

使用 Python 3.11 或更新版本执行本目录的 `scripts/check.py`，唯一参数是本次收到的 `eval-context.json` 的绝对路径。路径含空格时须完整引用。

Windows PowerShell 中，先将 `$SkillDir` 设为当前已加载 Skill 的实际目录。在 Judge 工作目录执行下列命令。如果使用已激活的 Python 3.11+ 虚拟环境，将 `py -3` 替换为 `python`。

```powershell
$Context = (Resolve-Path -LiteralPath '.\eval-context.json').Path
py -3 -X utf8 (Join-Path $SkillDir 'scripts\check.py') $Context
```

脚本核对去除首尾空白后的回复是否恰好是 `42`，直接写入上下文指定的输出目录。保留脚本原始输出，禁止自行打分、补写或修改结果。若脚本失败，报告原始错误。

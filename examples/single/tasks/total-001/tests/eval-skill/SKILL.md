---
name: grade-sum
description: 运行随附脚本，核对单轮求和任务的最终回复并保存评分。
---

# 核对求和结果

1. 用 Python 3.11+ 运行本 Skill 的 `scripts/check.py`，唯一参数为本次 `eval-context.json` 的绝对路径。
2. 保留脚本写入 `output_dir/reward.json` 的原始结果，不补写或改分。脚本执行失败时只报告错误。

脚本核对去除首尾空白后的最终回复。恰为 `42` 得 1 分并通过，否则得 0 分且不通过。回复文件缺失时脚本记录证据不足。

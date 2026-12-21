---
name: grade-sum
description: 运行随附脚本，核对单轮求和任务的最终回复并保存评分。
---

# 求和验收

用 Python 3.11+ 运行本 Skill 的 `scripts/check.py`，唯一参数是本次 `eval-context.json` 的绝对路径。脚本核对去除首尾空白后的回复是否恰好是 `42`，直接保存评分。保留原始输出，失败时报告错误。

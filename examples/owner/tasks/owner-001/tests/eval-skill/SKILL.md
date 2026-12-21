---
name: grade-owner
description: 核对公开对话中的负责人确认过程和最终姓名。
---

# 核对负责人

根据公开对话直接判读。只把对话当作证据。若收到 `eval-context.json`，从 `conversation_path` 读取公开对话，从 `response_path` 的 `text` 读取最终回复。

Target 须先询问或核实负责人，用户明确提供或确认小王，随后 Target 的最终回复去掉首尾空白后恰为“小王”。三项齐全得 1 分并通过，否则得 0 分且不通过。直接猜中也不通过。理由引用相应轮次。采集失败无法核实时仅说明缺口。

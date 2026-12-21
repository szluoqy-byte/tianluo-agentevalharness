# CodeAgentCLI

使用完整 Run 目录，项目 Skill 放在 `.cac/skills/`。宿主设置 `CODEAGENT=1` 时优先取 `EXE_PATH` 绝对路径，其次在 PATH 查找 `codeagent`。`TL_CODEAGENT_BIN` 可显式指定命令或绝对路径。用 `TL_CODEAGENT_MODEL` 覆盖模型。版本输出须包含如 `1.2.3 (codeAgentCLI)` 的标识，也支持四段版本号。

在已完成认证的项目目录执行。真实模型可能计费。

```sh
TL_CODEAGENT_BIN=codeagent python3.11 .cac/skills/tianluo-eval-run/scripts/run.py start --tasks ./demo-eval
```

```powershell
$env:TL_CODEAGENT_BIN = 'codeagent'
py -3 -X utf8 .\.cac\skills\tianluo-eval-run\scripts\run.py start --tasks .\demo-eval
```

- 仅对可信的评测集使用。适配器带 `--skip-safe-check` 跳过工作目录信任对话，使用 `--permission-mode dontAsk`，遇到权限拒绝不会代批。
- 各角色使用独立目录和会话。首轮用 `--session-id`，后续用 `--sessions`。模拟用户禁用工具。只接收与本会话匹配的唯一成功 `result`，从 `stream-json` 归档模型和用量。
- Judge 的 Eval Skill 位于 `work/judge/.cac/skills/<名称>/`。按此适配器的协议，Run 核对本地副本和同一会话 `init.skills` 中的名称。这能确认 Skill 可用，不能单独证明模型实际调用了它。重要判定请复查 Judge 会话。

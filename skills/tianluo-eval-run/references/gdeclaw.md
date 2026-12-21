# 本机 GDEClaw

使用完整 Run 目录。先启动本机 GDEClaw 服务，为评测准备独立的默认工作区。Run 仅在显式设置 `TL_GDECLAW_URL` 时连接，地址限 `127.0.0.1`、`localhost` 或 `[::1]`，保留服务的 API 路径。不要把令牌写进 URL、命令或任务文件。

- `GDECLAW_HOME` 指向包含 `workspaces/default/` 的主目录。未指定时尝试读取本机 GDEClaw 路径配置，再回退到 `~/.gdeclaw`。
- 优先使用环境中的 `TL_GDECLAW_TOKEN`。未设置时，运行 Python 需能导入本机 `gdeclaw` 包并读取已登录的 OAuth 会话。显式提供令牌和主目录时只需 Python 3.11+ 标准库。
- 安装到 GDEClaw 时把安装器的 `--project` 指向 `workspaces/default/`。安装器只复制文件。若要在界面中调用，按需在 GDEClaw 中启用已安装的天罗 Skill。

在评测项目中设置 `RUN` 或 `$Run` 为完整 Run 目录下 `scripts/run.py` 的绝对路径。以下命令使用示例服务地址。

```sh
TL_GDECLAW_URL=http://127.0.0.1:8088/api python3.11 "$RUN" start --tasks ./demo-eval
```

```powershell
$env:TL_GDECLAW_URL = 'http://127.0.0.1:8088/api'
py -3 -X utf8 $Run start --tasks .\demo-eval
```

## 运行边界

- 每个角色独立聊天，服务共享默认工作区。一个 Job 内按试次串行执行。避免其他 Job 或日常会话同时使用该工作区。Target 的文件操作目录通过附加文本告知，实际文件权限和工具隔离由服务端决定。模拟用户发生工具调用时 Run 拒收回复，无法撤销已发生的操作。
- Judge 加载规则前，Run 将快照以本次会话的唯一名称临时发布到 `skills/tl-<会话 ID>/` 并在 `skill.json` 中启用。核对 Skill 调用、对应回执及目录或正文。停止后只清理该临时条目和副本。
- 每轮的 `task.json` 保存聊天和任务标识，`events.jsonl` 保存终态。恢复时使用同一服务、工作区和认证方式。无法确认任务状态时保留现场，先核对原会话再恢复。模型与用量取自聊天历史中可用的记录。

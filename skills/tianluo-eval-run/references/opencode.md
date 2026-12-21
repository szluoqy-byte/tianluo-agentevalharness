# OpenCode CLI

在 OpenCode CLI 中调用 Run。纯对话试跑使用 [task 子会话](https://github.com/anomalyco/opencode/blob/v1.17.8/packages/opencode/src/tool/task.ts)，按返回的任务 ID 续接。以下说明用于完整 Job。

## 选择 CLI

在宿主的 Shell 中保留 `OPENCODE=1`，Run 会在 PATH 查找 `opencode`。普通终端、多个安装版本或宿主未传递标识时，为当前命令指定 `TL_OPENCODE_BIN`。不要同时指定另一个平台。在已配置模型的本地项目目录执行，命令可能产生费用。

```sh
RUN="$PWD/.opencode/skills/tianluo-eval-run/scripts/run.py"
TL_OPENCODE_BIN=opencode python3.11 "$RUN" start --tasks ./demo-eval
```

```powershell
$Run = Join-Path $PWD.Path '.opencode\skills\tianluo-eval-run\scripts\run.py'
$env:TL_OPENCODE_BIN = 'opencode'
py -3 -X utf8 $Run start --tasks '.\demo-eval'
```

## 执行与归档

- 使用 [OpenCode v1 CLI](https://opencode.ai/v1/docs/cli/)，本地测试版本为 1.17.8。开始前用 `opencode session list -n 1` 初始化本地会话库，丢弃输出，避免首次并发建表冲突。
- 每轮用 `opencode run --format json --dir <角色目录>` 从标准输入读取请求。首次记录 CLI 返回的会话 ID，后续用 `--session` 接续。只接收完整结束的最后一步。模拟用户在独立目录使用禁止工具的专用角色，按文本追问补答。Run 不批准权限。
- Judge 的 `skill` 工具必须成功加载本次 `work/judge/.opencode/skills/<名称>/`。缺少回执或路径不符时不采信评分。
- 用 [opencode export](https://opencode.ai/v1/docs/cli/#export) 核对会话和角色目录，将记录存入 `<角色>/session/session.json`。实际模型取自成功的助手消息。配置模型只记录能从 `OPENCODE_CONFIG_CONTENT` 直接读取的名称，未知则留空。导出失败时保留本地轮次记录，检查 `result.json` 的 `export_errors`。

恢复时使用原 CLI、用户配置和会话存储。

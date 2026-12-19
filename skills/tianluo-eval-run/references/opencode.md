# 连接本机 OpenCode

当前适配器用于与 Run 共用文件系统的 OpenCode v1 服务。已在 1.17.8 上用本机脚本模型验证会话、原生问题、工具权限和指定 Skill 的加载路径，并用真实模型完成单条多轮工单的执行、评分与归档。模型的业务判断仍须按实际选用的模型验收。

## 连接已有服务

让运行 Skill 的进程继承 `TL_OPENCODE_URL`，例如 `http://127.0.0.1:4096`。只接受带端口的本机地址，不能在地址内嵌入密码。若服务启用了认证，在进程环境提供相同的 `OPENCODE_SERVER_PASSWORD` 和可选的 `OPENCODE_SERVER_USERNAME`，默认用户名为 `opencode`。不要把凭据放进任务、提示词或报告。

Run 不会扫描端口，也不会启动另一个运行态。缺少连接地址时，先确认调用方的服务绑定。只有明确要新建本机测试服务时，才可以在已配置测试模型的终端执行以下命令。请先通过环境配置密码。

```sh
export TL_OPENCODE_URL=http://127.0.0.1:4096
OPENCODE_ENABLE_QUESTION_TOOL=1 opencode serve --hostname 127.0.0.1 --port 4096
```

在调用 Run 的进程中也要设置相同的地址和认证环境。服务进程须独立于控制会话并保持在线。请勿将包含凭据的启动命令写入日志。恢复沿用原服务地址、配置目录和状态目录，恢复前会核对会话及工作目录。

## 排查未评分的任务

- 每轮对话先立即查询。等待同一轮回复时，检查间隔从 0.15 秒递增到最多 1 秒，避免长时间生成期间频繁请求。该等待计入原有任务超时，不会重发指令。
- 报告出现 `target 等待平台权限（bash），禁止代批` 时，查看对应 Trial 的 `target/session/session.json`，定位中断的工具调用。Judge 的请求则查看 `judge/session/session.json`。命令参数可能包含敏感数据，报告仅显示权限名称。即使已经生成文件，执行异常也不会送交 Judge。
- 若确认是可信任务需要的命令，在独立评测服务中预先配置最小权限。保留其他命令的确认机制。平台权限请求不会发给模拟用户。
- `/permission` 或 `/question` 连接超时表示查询失败，无法据此确定是否等待审批或追问。出现 `RECOVERY_REQUIRED` 时先恢复同一服务，再执行 `resume`。已进入 `COLLECTING` 或 `PERSISTING` 的 Trial 会继续归档或落盘，保留原异常。使用临时端口时请保存服务地址和状态目录，避免中断后无法重连。

## 会话与证据

- Run 记录服务版本和 `/config` 返回的配置模型，并从本会话的助手消息提取 `providerID/modelID`。如果只返回 `modelID`，则仅记录该值。用户消息指定的模型和错误消息不计入实际模型。
- Target、模拟用户和 Judge 使用独立的普通会话。仅模拟用户会话禁用所有工具。执行和判分沿用平台已有权限。平台请求权限时，Run 不会授权，按异常处理。
- 直接追问通过原会话续聊。启用原生 [question 工具](https://opencode.ai/v1/docs/tools/#question) 后，Run 把答案提交给匹配会话的请求 ID，避免重复发送用户消息。终止时核实会话已空闲，拒绝残留的本会话问题或权限请求，并复查是否已清空。
- Judge 工作目录下的 `.opencode/skills/<name>/` 保存本次 Eval Skill。需有成功的原生 skill 调用且工具返回目录匹配。若名称冲突导致加载了全局副本，评估按异常处理。
- 原生会话信息及消息归档到各角色的 `session/session.json`。其中可能含对话、用户定义、工具输出和工作路径。分享报告前请单独核对证据的可见范围。独立目录不能隔离同机文件访问或全局记忆，首版仅用于可信任务与可信环境脚本。

[OpenCode 1.17.8 服务端 API](https://github.com/anomalyco/opencode/blob/v1.17.8/packages/web/src/content/docs/server.mdx) 与[原生请求协议](https://github.com/anomalyco/opencode/blob/v1.17.8/packages/sdk/js/src/v2/gen/sdk.gen.ts#L2835-L2934)可用于排查版本不一致。

# 新增一个 Job 适配器

只在 `scripts/runtime/adapters/` 添加一个受信任的 Python 文件。用 `demo.py` 举例，文件开头的说明和类属性可以这样写。

```python
"""Demo CLI

在宿主中保留 DEMO_HOST=1。普通终端设置 TL_DEMO_BIN 指向已认证的命令。
"""

from .cli import CLIAdapter


class DemoAdapter(CLIAdapter):
    type = "demo"
    private_dir = ".demo"
    signals = ("TL_DEMO_BIN", "DEMO_HOST=1")
    secrets = ("DEMO_API_KEY",)
```

## 声明与发现

- 每个文件只有一个带 `type` 的顶层 `*Adapter` 类。ID 与文件名去掉 `.py` 后一致，用小写字母开头，可含数字和下划线。模块说明首行用作标题，正文写认证、使用方式、权限和限制。
- 类属性直接写字面量。Run 仅读取本目录的普通文件，不递归，不执行声明。实际运行时才导入匹配的模块。不要从任务、工作目录或环境变量加载适配器代码。
- `signals` 中任一条件成立即匹配。变量名表示非空，`名称=值` 表示精确匹配。多种运行态同时匹配会停止。恢复时只认原 ID 和实例。
- `private_dir` 指定私有目录，归档时排除。Judge 默认在其工作目录的 `<private_dir>/skills/` 中暂存本次评分规则。
- `secrets` 可选，只列变量名。Run 直接执行的环境脚本和 `judge.py` 不继承这些变量。共享工作区需要逐条执行时声明 `serial = True`，默认支持并发。

## 实现会话

CLI 可继承 [CLIAdapter](../scripts/runtime/adapters/cli/__init__.py)，实现 `connect`、`_role_env`、`_command`、`_result`、`_loaded` 和 `export`。如需用 `cls.executable("demo")` 查找默认命令，请把指定二进制路径的变量放在 `signals` 首位。使用相同流式协议的 CLI 可复用 [StreamJSONAdapter](../scripts/runtime/adapters/cli/stream_json.py)。

其他传输可用 `from . import Adapter, Event, SessionExport` 引入[公共接口](../scripts/runtime/adapters/__init__.py)。`Adapter` 提供默认的 Skill 暂存目录、轮次回执 ID 和实例指纹计算。

- `connect(workspace)` 返回带 `runtime_version`、`configured_model` 和 `instance_id` 的实例。实例标识用于恢复校验，不能包含明文凭据。
- `submit(meta, folder, text)` 提交一次并保存原文及回执。`confirm(meta, folder)` 核对会话和轮次，不能确认时抛出 `RecoveryRequired`，禁止重发。
- 异步 `wait(meta, folder, check_cancel)` 响应取消，普通回复返回 `Event("turn_end", text)`。异步 `stop(meta, folder)` 确认停止。禁止代批或把工具请求、权限审批转交模拟用户。
- 仅在 Target 的 `meta["can_reply"]` 为真且宿主已停在可续聊的公开提问时，可返回 `Event("question", text)`。核实本轮和原会话，只转述题面及可见选项。已超时或无法核实则报异常。
- `skill_directory(workspace, name)` 返回评分规则的暂存位置。`name` 是 Run 为 Judge 会话分配的临时名称，已用于副本的 YAML 头和加载指令。共享目录适配器可用 `from . import judge_skill_name` 引入公共函数，按 `judge_skill_name(meta["id"])` 发布和清理本次副本。
- `verify_skill(meta, folder, name)` 核对本次会话按临时名称发起的调用和成功回执。有路径回执时匹配实际发布目录，只有可用名单时返回 `False`。`export(meta, dest)` 保存会话并返回 `SessionExport`。

用 `python3.11 scripts/run.py adapters demo` 核对说明。在临时项目检查一次新建、续聊、权限拒绝、中断恢复和重评。适配器负责宿主交互，Agent 判分时由 Judge Agent 原生加载 Judge Skill。生效评分目录有 `judge.py` 时，Run 跳过 Judge 会话和原生 Skill 加载，直接执行脚本。

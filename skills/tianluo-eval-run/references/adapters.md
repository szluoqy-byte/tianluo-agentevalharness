# 接入 Agent Runtime

[注册器](../scripts/runtime/adapters/registry.py)只扫描当前 Run Skill 内的 `scripts/runtime/adapters/*/adapter.py`。子目录名须为合法 Python 标识符且不以下划线开头。适配器随 Skill 分发，数据集里的 Python 文件不会作为适配器加载。

## 声明与选择

新建 `adapters/example/adapter.py` 并导出 `ADAPTER` 类。以下片段仅展示声明，接入时还需要实现 [Adapter 协议](../scripts/runtime/adapters/base.py)的所有必选方法。

```python
from ..base import AdapterSpec

class ExampleAdapter:
    type = "example"
    version = "0.1.0"
    spec = AdapterSpec(
        hint="检查 TL_EXAMPLE_URL，参见 references/example.md",
        private_dirs=(".example",),
        secret_env=("EXAMPLE_TOKEN",),
    )

    # 在此实现 Adapter 协议。

ADAPTER = ExampleAdapter
```

- `type` 是唯一运行态标识，`version` 是适配器版本。加载失败、重名、缺少方法、同步与异步声明不符或参数无法按约定调用时，注册器在连接前报错。
- `detect(workspace)` 只检查本地上下文。新 Job 必须恰好匹配一个适配器。未匹配时展示各自的 `hint`，优先提示如何在宿主内调用。
- `connect(workspace)` 校验平台并返回本类实例，提供稳定的 `instance_id`、平台版本 `runtime_version` 和可公开的 `model_config`。配置模型未知时使用 `{"model": None}`。不要复制整份配置或凭证。后台接管按原 Job 的 `runtime_type` 重新连接并比对 `instance_id`。
- `private_dirs` 声明交付物中应跳过的目录名，`secret_env` 声明准备和清理脚本不能继承的变量名。两者使用元组，框架对所有已安装适配器取并集。
- 可选的 `worker_context()` 返回后台进程需要额外继承的环境变量字典和文件描述符元组。启动器在原宿主进程树中完成识别，仅将这些信息传给后台进程，不写入 Job。前台直接使用已绑定的实例。Windows 通过 [handle_list](https://docs.python.org/3/library/subprocess.html#subprocess.STARTUPINFO.lpAttributeList) 传递指定的底层句柄以维持服务生命周期，子进程不能假定文件描述符编号不变。
- 使用 `host_path` 处理宿主回报的盘符和 Git Bash 路径。启动子进程时保留参数边界，后台和停止逻辑复用 [processes.py](../scripts/runtime/processes.py)。只停止自己启动并仍持有的子进程。

## 会话与证据

| 操作 | 约定 |
|---|---|
| `create_session`、`submit`、`poll` | 按角色创建独立会话，在原会话续聊。返回有稳定 ID 的事件。权限请求使用 `permission`，禁止转给模拟用户批准。 |
| `find_session`、`restore_submission` | 按操作 ID 和工作目录核实回执。无法确认时分别返回 `None`、`False`，让 Job 暂停，避免重复提交。 |
| `skill_directory`、`verify_skill` | 指定 Judge 的本地 Skill 路径，并核实实际加载了本次快照。 |
| `stop`、`export` | 确认会话停止后将原生记录写入指定目录。返回 `SessionExport(usage=用量字典, models=模型名元组)`。按出现顺序去重，未知用空元组。 |

普通文本追问通过 `turn_end` 和下一次 `submit` 处理。支持原生结构化追问时才声明 `native_questions=True`，实现 `NativeQuestions.respond`，通过 `question` 事件传递请求 ID 与问题列表。可对照 [OpenCode](../scripts/runtime/adapters/opencode/adapter.py) 和 [Claude Code](../scripts/runtime/adapters/claude_code/adapter.py)。

## 离线检查

在 Run Skill 的 `scripts/` 目录执行以下命令，只加载注册声明和检查方法，不连接运行态。新适配器应将网络、CLI 和认证操作放在 `connect` 及后续方法中。

```powershell
py -3 -X utf8 -B -c 'from runtime.adapters.registry import discover; print(sorted(discover()))'
```

```sh
python3.11 -B -c 'from runtime.adapters.registry import discover; print(sorted(discover()))'
```

"""Read-only structural checks for TianLuo assets. Never import task code."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import tomllib
from pathlib import Path

MARKERS = {"task.toml", "instruction.md", "user.md", "environment", "tests", "solution"}
ASSET_ERRORS = (ValueError, OSError, RuntimeError, OverflowError)


def under(root: Path, path: Path) -> Path:
    real = path.resolve(strict=True)
    if not real.is_relative_to(root):
        raise ValueError(f"引用或符号链接越出 Dataset: {path}")
    return real


def inspect_tree(root: Path, item: Path, parents=()) -> None:
    real = under(root, item)
    if real in parents:
        raise ValueError(f"目录循环引用: {item}")
    if real.is_dir():
        for child in sorted(item.iterdir()):
            inspect_tree(root, child, parents + (real,))
    elif not real.is_file():
        raise ValueError(f"不支持的文件类型: {item}")


def read(path: Path) -> str:
    value = path.read_text(encoding="utf-8-sig").strip()
    if not value:
        raise ValueError(f"空白文件: {path}")
    return value


def read_config(path: Path) -> dict:
    with path.open("rb") as stream:
        return tomllib.load(stream)


def check_skill(path: Path) -> str:
    header = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*\n(.+)", read(path), re.DOTALL)
    if not header or not header[2].strip():
        raise ValueError("SKILL.md 缺少 YAML 头或评估规则正文")
    for key in ("name", "description"):
        matches = re.findall(rf"^{key}:[ \t]*(.*)$", header[1], re.MULTILINE)
        if len(matches) != 1:
            raise ValueError(f"SKILL.md 应含唯一的 {key}")
        value = re.split(r"\s+#", matches[0].strip(), maxsplit=1)[0].strip("\"'").strip()
        if value in {"", "null", "~"} or value.startswith("#"):
            raise ValueError(f"SKILL.md 缺少有效的 {key}")
        if key == "name" and (
            len(value) > 64 or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", value)
        ):
            raise ValueError("name 应为 1 至 64 位小写字母、数字及连字符")
    return header[2]


def review(source: Path) -> dict:
    issues, tasks, ids = [], [], set()
    task_id = None

    def report(file: Path, reason, fix: str, severity="error"):
        issues.append(
            {
                "task_id": task_id,
                "severity": severity,
                "path": str(file),
                "message": str(reason),
                "suggestion": fix,
            }
        )

    def check(file, fix, action, *args):
        try:
            return action(*args)
        except ASSET_ERRORS as exc:
            report(file, exc, fix)
            return None

    def table(config, key):
        val = config.get(key, {})
        if not isinstance(val, dict):
            report(config_path, f"{key} 的类型错误", "改为 TOML 表")
            return {}
        return val

    def reference(value, default):
        if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
            raise ValueError(f"引用应是相对路径: {value!r}")
        item = Path(os.path.normpath(folder / value))
        if not item.is_relative_to(root):
            raise ValueError(f"引用越出 Dataset: {value}")
        if item != folder / default:
            inspect_tree(root, item)
        return item

    source = source.expanduser().absolute()
    try:
        if source.parent.name == "tasks" and not (source / "tasks").is_dir():
            root = source.parent.parent.resolve(strict=True)
            folders = [root / "tasks" / source.name]
        else:
            base = (
                source.parent
                if source.name == "tasks" and not (source / "tasks").is_dir()
                else source
            )
            root = base.resolve(strict=True)
            tree = root / "tasks"
            under(root, tree)
            folders = []
            for item in sorted(tree.iterdir()):
                if item.is_symlink():
                    under(root, item)
                if item.is_dir() and any(p.name in MARKERS for p in item.iterdir()):
                    folders.append(item)
        if not folders:
            raise ValueError("目录内没有可审查的任务")
        shared = root / "shared"
        if shared.exists() or shared.is_symlink():
            check(shared, "核对共享目录的路径和文件类型", inspect_tree, root, shared)
    except ASSET_ERRORS as exc:
        report(source, exc, "指定 Dataset、tasks 或 tasks 下的单个 Task 目录")
        folders = []

    for folder in folders:
        task_id = folder.name
        start = len(issues)
        try:
            inspect_tree(root, folder)
        except ASSET_ERRORS as exc:
            report(folder, exc, "修复无效、越界或循环引用")
            continue
        config_path = folder / "task.toml"
        config = check(config_path, "提供可解析的 UTF-8 task.toml", read_config, config_path) or {}
        tl = table(config, "tianluo")
        env = table(tl, "environment")
        name = tl.get("task_id", task_id)
        if (
            not isinstance(name, str)
            or not name.strip()
            or not name.isprintable()
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
        ):
            report(config_path, "task_id 无效", "使用单层安全目录名")
        else:
            task_id = name
            if task_id in ids:
                report(config_path, "Task ID 重复", "为每条任务分配唯一标识")
            ids.add(task_id)
        for key, section in (
            ("agent", table(config, "agent")),
            ("verifier", table(config, "verifier")),
            ("tianluo.environment", env),
        ):
            value = section.get("timeout_sec", 1)
            if (
                type(value) not in (int, float)
                or value <= 0
                or (type(value) is float and not math.isfinite(value))
            ):
                report(config_path, f"{key}.timeout_sec 无效", "改为有限正数")
        prompt = folder / "instruction.md"
        instruction = check(prompt, "提供非空 UTF-8 初始指令", read, prompt)
        profile = folder / "user.md"
        limit = tl.get("max_user_replies", 5)
        if type(limit) is not int or limit <= 0:
            report(config_path, "max_user_replies 无效", "改为正整数，默认为 5")
        if profile.exists():
            user = check(profile, "补充有效交互原则，单轮任务移除空文件", read, profile)
            if user and instruction:
                if user in instruction:
                    report(prompt, "初始指令包含完整用户定义", "核实是否提前暴露信息", "warning")
                if re.search(r"(?:禁止|不要|不得)(?:向我)?(?:提问|追问|询问)", instruction):
                    report(
                        profile,
                        "指令限制提问，但启用了模拟用户",
                        "核实任务能否获得必要信息",
                        "warning",
                    )
        elif "max_user_replies" in tl:
            report(
                config_path, "缺少 user.md，任务按单轮运行", "无需交互时可省略回复上限", "warning"
            )

        for kind in ("prepare", "cleanup"):
            default = f"environment/{kind}.sh"
            if kind in env or (folder / default).exists():
                file = check(
                    config_path,
                    f"核实 {kind} 的相对路径",
                    reference,
                    env.get(kind, default),
                    default,
                )
                if file and (not file.is_file() or file.suffix not in {".py", ".sh"}):
                    report(file, f"{kind} 入口无效", "使用可读的 .sh 或 .py 文件")
        default = "tests/eval-skill"
        skill = check(
            config_path,
            "修正显式 eval_skill 引用，不能回退到本地副本",
            reference,
            tl.get("eval_skill", default),
            default,
        )
        if skill:
            entry = skill / "SKILL.md"
            body = check(entry, "核对评估入口、名称、说明及规则", check_skill, entry)
            if body and re.search(r"酌情(?:给分|评分)|凭感觉|综合表现打分", body):
                report(entry, "发现主观打分措辞", "核实每个分档是否有可复查的证据", "warning")

        tasks.append(
            {
                "task_id": task_id,
                "path": str(folder),
                "eval_skill": str(skill) if skill else None,
                "user_simulation": profile.exists(),
                "valid": not any(i["severity"] == "error" for i in issues[start:]),
            }
        )

    return {
        "ok": not any(i["severity"] == "error" for i in issues),
        "task_count": len(folders),
        "tasks": tasks,
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="只读校验天罗任务结构")
    parser.add_argument("path", type=Path, help="Dataset、tasks 或单个 Task 目录")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结构化诊断")
    args = parser.parse_args()
    result = review(args.path)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"任务 {result['task_count']} 条，结构检查{'通过' if result['ok'] else '未通过'}")
        for i in result["issues"]:
            print(
                f"[{i['severity']}] {i['task_id'] or '-'} {i['path']} {i['message']}。{i['suggestion']}"
            )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

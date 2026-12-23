"""Read-only structural checks for TianLuo assets. Never import task code."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

_OPTIONS = {
    "target_timeout", "judge_timeout", "environment_timeout", "max_user_replies",
    "judge_dir", "prepare", "cleanup",
}
MARKERS = {"task.toml", "instruction.md", "user.md", "environment", "tests", "solution"}
ASSET_ERRORS = (ValueError, OSError, RuntimeError, OverflowError)
SCRIPTS = (".py", ".ps1", ".sh")


def portable_name(name) -> bool:
    """Use the same portable filename rules in each standalone skill."""
    return (
        isinstance(name, str)
        and bool(name)
        and name.isprintable()
        and not name.endswith((" ", "."))
        and not re.search(r'[\\/:*?"<>|]', name)
        and not re.fullmatch(
            r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]",
            name.partition(".")[0].rstrip(" ").upper(),
        )
    )


def is_task(folder: Path) -> bool:
    return folder.is_dir() and any(p.name.casefold() in MARKERS for p in folder.iterdir())


def children(directory: Path):
    seen = set()
    for item in sorted(directory.iterdir(), key=lambda p: p.name):
        if not portable_name(item.name):
            raise ValueError(f"文件或目录名不适用于 Windows: {item}")
        if item.name.casefold() in seen:
            raise ValueError(f"文件或目录名冲突（忽略大小写）: {item}")
        seen.add(item.name.casefold())
        yield item


def script_path(folder, config, key):
    if key in config:
        return config[key]
    directory = folder / "environment"
    if not directory.is_dir():
        return None
    names = {key + ext for ext in SCRIPTS}
    found = [p for p in directory.iterdir() if p.name.casefold() in names]
    if len(found) > 1:
        raise ValueError(f"多个默认 {key} 脚本，请在 task.toml 指定 {key}")
    return found[0].relative_to(folder).as_posix() if found else None


def under(root: Path, path: Path) -> Path:
    real = path.resolve(strict=True)
    if not real.is_relative_to(root):
        raise ValueError(f"引用或符号链接越出 Dataset: {path}")
    return real


def inspect_tree(root: Path, item: Path, verified: set[Path], parents=()) -> None:
    if item in verified:
        return  # Shared evaluators can be referenced by every task.
    real = under(root, item)
    if real in parents:
        raise ValueError(f"目录循环引用: {item}")
    if real.is_dir():
        for child in children(item):
            inspect_tree(root, child, verified, parents + (real,))
    elif not real.is_file():
        raise ValueError(f"不支持的文件类型: {item}")
    verified.add(item)


def read(path: Path) -> str:
    value = path.read_text(encoding="utf-8-sig")
    if not value.strip():
        raise ValueError(f"空白文件: {path}")
    return value


def read_config(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def check_skill(path: Path) -> None:
    header = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*\n(.+)", read(path), re.DOTALL)
    if not header or not header[2].strip():
        raise ValueError("SKILL.md 缺少 YAML 头或评估规则正文")
    for key in ("name", "description"):
        matches = re.findall(rf"^{key}:[ \t]*(.*)$", header[1], re.MULTILINE)
        if len(matches) != 1:
            raise ValueError(f"SKILL.md 应含唯一的 {key}")
        value = matches[0].strip()
        if value.startswith(('"', "'")) and value.endswith(value[0]):
            value = value[1:-1].strip()
        else:
            value = re.split(r"(?:^|\s+)#", value, maxsplit=1)[0]
        if value in {"", "null", "~"}:
            raise ValueError(f"SKILL.md 缺少有效的 {key}")
        if key == "name" and (
            not portable_name(value)
            or len(value) > 64
            or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", value)
        ):
            raise ValueError("name 应为 1 至 64 位小写字母、数字及连字符，不能是 Windows 设备名")


def judge_entry(directory: Path) -> Path:
    # Match the reserved names exactly, even on case-insensitive disks.
    names = os.listdir(directory)
    if "judge.py" in names:
        script = directory / "judge.py"
        if not script.is_file():
            raise ValueError(f"保留评分入口必须是 Python 文件: {script}")
        return script
    skill = directory / "judge-skill"
    if "judge-skill" in names and skill.is_dir() and "SKILL.md" in os.listdir(skill):
        return skill / "SKILL.md"
    raise ValueError(f"评分目录缺少 judge.py 或 judge-skill/SKILL.md: {directory}")


def review(source: Path) -> dict:
    issues, tasks, verified = [], [], set()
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

    def reference(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"引用应是相对路径: {value!r}")
        value = value.replace("\\", "/")
        if value.startswith("/") or any(
            part not in ("", ".", "..") and not portable_name(part) for part in value.split("/")
        ):
            raise ValueError(f"引用应是可移植的相对路径: {value!r}")
        item = Path(os.path.normpath(folder / value))
        if not item.is_relative_to(root):
            raise ValueError(f"引用越出 Dataset: {value}")
        inspect_tree(root, item, verified)
        return item

    source = source.expanduser().absolute()
    try:
        single = False
        if source.parent == source.parent.parent / "tasks":
            # A dataset itself may live under a directory called tasks.
            root = source.parent.parent.resolve(strict=True)
            under(root, source)
            single = is_task(source)
        if not single:
            container = source == source.parent / "tasks" and not (source / "tasks").is_dir()
            root = (source.parent if container else source).resolve(strict=True)
        tree = root / "tasks"
        under(root, tree)
        folders = [tree / source.name] if single else list(children(tree))
        shared = root / "shared"
        if os.path.lexists(shared):
            check(shared, "核对共享目录的路径和文件类型", inspect_tree, root, shared, verified)
    except ASSET_ERRORS as exc:
        report(source, exc, "指定 Dataset、tasks 或 tasks 下的单个 Task 目录")
        folders = []

    for folder in folders:
        task_id = folder.name
        task = {"task_id": task_id, "path": str(folder), "judge_dir": None, "judge_entry": None,
                "grading_mode": None, "user_simulation": None, "valid": False}
        start = len(issues)
        try:
            if not portable_name(folder.name):
                raise ValueError(f"任务目录名不适用于 Windows: {folder.name!r}")
            under(root, folder)  # Check junctions before enumerating task markers.
            if not is_task(folder):
                continue
            inspect_tree(root, folder, verified)
        except ASSET_ERRORS as exc:
            report(folder, exc, "修复无效、越界或循环引用")
            tasks.append(task)
            continue
        config_path = folder / "task.toml"
        config = check(config_path, "提供可解析的 UTF-8 task.toml", read_config, config_path) or {}
        if extra := config.keys() - _OPTIONS:
            report(config_path, f"task.toml 未知字段: {sorted(extra)}", "只保留生效的顶层选项")
        for key in ("target_timeout", "judge_timeout", "environment_timeout"):
            value = config.get(key, 1)
            if type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
                report(config_path, f"{key} 无效", "改为有限正数")
        prompt = folder / "instruction.md"
        check(prompt, "提供非空 UTF-8 初始指令", read, prompt)
        profile = folder / "user.md"
        limit = config.get("max_user_replies", 5)
        if type(limit) is not int or limit <= 0:
            report(config_path, "max_user_replies 无效", "改为正整数，默认为 5")
        task["user_simulation"] = profile.exists()
        if task["user_simulation"]:
            check(profile, "补充有效交互原则，单轮任务移除空文件", read, profile)
            if type(limit) is int and limit > 0:
                task["max_user_replies"] = limit
        elif "max_user_replies" in config:
            report(
                config_path, "缺少 user.md，任务按单轮运行", "无需交互时可省略回复上限", "warning"
            )

        for kind in ("prepare", "cleanup"):
            hint = f"核实 {kind} 的相对路径"
            value = check(config_path, hint, script_path, folder, config, kind)
            if value is not None:
                file = check(config_path, hint, reference, value)
                if file and file.is_file() and file.suffix.lower() in SCRIPTS:
                    task[kind] = str(file)
                elif file:
                    report(file, f"{kind} 入口无效", "使用可读的 .py、.ps1 或 .sh 文件")
        directory = check(
            config_path if "judge_dir" in config else folder / "tests",
            "核对评分目录，显式指定 judge_dir 后不回退到默认入口",
            reference,
            config.get("judge_dir", "tests"),
        )
        if directory:
            task["judge_dir"] = str(directory)
            entry = check(directory, "提供 judge.py 或 judge-skill/SKILL.md", judge_entry, directory)
            if entry:
                task["judge_entry"] = str(entry)
                if entry.name == "judge.py":
                    task["grading_mode"] = "script"
                    skill = directory / "judge-skill"
                    if skill.is_dir():
                        report(skill, "judge.py 拥有最终判分权，judge-skill/ 不生效",
                               "仅保留需要的评分入口。若由 Judge Agent 判分，请移除或改名 judge.py", "warning")
                else:
                    task["grading_mode"] = "judge"
                    check(entry, "核对 Judge Skill 的名称、说明及规则", check_skill, entry)

        task["valid"] = not any(i["severity"] == "error" for i in issues[start:])
        tasks.append(task)

    if not tasks and not issues:
        task_id = None
        report(source, "目录内没有可审查的任务", "指定 Dataset、tasks 或 tasks 下的单个 Task 目录")
    return {
        "ok": not any(i["severity"] == "error" for i in issues),
        "task_count": len(tasks),
        "tasks": tasks,
        "issues": issues,
    }


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="只读校验天罗任务结构")
    parser.add_argument("path", type=Path, help="Dataset、tasks 或单个 Task 目录")
    parser.add_argument("--details", action="store_true", help="返回全部任务路径和问题")
    args = parser.parse_args()
    result = review(args.path)
    if not args.details:
        tasks = result.pop("tasks")
        issues = result["issues"]
        errors = sum(i["severity"] == "error" for i in issues)
        result.update(
            multi_turn=sum(bool(t["user_simulation"]) for t in tasks),
            script=sum(t.get("grading_mode") == "script" for t in tasks),
            judge=sum(t.get("grading_mode") == "judge" for t in tasks),
            prepare=sum("prepare" in t for t in tasks),
            cleanup=sum("cleanup" in t for t in tasks),
            errors=errors, warnings=len(issues) - errors,
        )
        if len(issues) > 5:
            result["issues"] = sorted(issues, key=lambda i: i["severity"])[:5]
            result["issues_omitted"] = len(issues) - 5
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

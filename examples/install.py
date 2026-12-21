"""Optional project-local copy helper. None of the four skills imports this file."""

import argparse
import shutil
import stat
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "skills"
ENTRIES = {"design": "create", "review": "validate", "run": "run", "analysis": "analyze"}
SCRIPTS = SOURCE / "tianluo-eval-run/scripts"


def linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    # Windows name-surrogate reparse points include directory junctions.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def check_directory(path):
    if linked(path) or (path.exists() and not path.is_dir()):
        raise ValueError(f"请先处理符号链接、目录联接或同名文件，未写入 {path}")


def contents(root):
    """Compare file contents, ignoring interpreter and desktop artifacts."""
    files = {}
    pending = [root]
    while pending:
        seen = set()
        for item in pending.pop().iterdir():
            name = item.name.casefold()
            if linked(item):
                raise ValueError(f"不复制符号链接或目录联接 {item}")
            if name in {"__pycache__", ".ds_store", "desktop.ini", "thumbs.db"} or name.endswith(
                (".pyc", ".pyo")
            ):
                continue
            if name in seen:
                raise ValueError(f"同一目录下存在大小写冲突 {item}")
            seen.add(name)
            if name == ".env" or name.startswith(".env."):
                raise ValueError(f"请将本地环境配置放在 Skill 目录之外 {item}")
            if item.is_dir():
                pending.append(item)
            elif item.is_file():
                files[item.relative_to(root)] = item.read_bytes()
            else:
                raise ValueError(f"不复制特殊文件 {item}")
    return files


def matches_name(files, name):
    header = files.get(Path("SKILL.md"), b"").removeprefix(b"\xef\xbb\xbf").splitlines()
    return (
        header[:1] == [b"---"]
        and b"---" in header[1:]
        and f"name: {name}".encode() in header[1 : header.index(b"---", 1)]
    )


def install(project, roles, check, update, adapter):
    if not project.is_dir():
        raise ValueError(f"请指定已有项目目录 {project}")
    base = project / adapter.install_dir
    dest = base / "skills"
    backups = base / "tianluo-backups"
    check_directory(SOURCE)
    check_directory(base)
    check_directory(dest)
    print(f"目标目录  {dest}")
    plan = []
    conflict = False
    for role in dict.fromkeys(roles):
        name = f"tianluo-eval-{role}"
        src, target = SOURCE / name, dest / name
        check_directory(src)
        check_directory(target)
        files = contents(src)
        if not matches_name(files, name):
            raise ValueError(f"源目录缺少有效的 SKILL.md 或名称不符 {src}")
        entry = Path("scripts") / f"{ENTRIES[role]}.py"
        if not files.get(entry):
            raise ValueError(f"源目录缺少有效脚本 {src / entry}")
        replacing = target.exists()
        if replacing:
            current = contents(target)
            if current == files:
                print(f"一致      {name}")
                continue
            diff = sorted(k for k in files.keys() | current.keys() if files.get(k) != current.get(k))
            print(f"有差异    {name}（{len(diff)} 个文件，首项 {diff[0]}）")
            if not update:
                conflict = True
                continue
            if not matches_name(current, name):
                raise ValueError(f"无法确认原 Skill 名称，请先人工移走同名目录 {target}")
            check_directory(backups)
        else:
            print(f"缺少      {name}")
        plan.append((src, target, files, replacing))

    if conflict:
        print("未写入。核对差异后可用 --update 备份并更新。", file=sys.stderr)
        return 1
    if check or not plan:
        return int(bool(plan))

    dest.mkdir(parents=True, exist_ok=True)
    backup = None
    # Stage outside the discovery directory, on the same filesystem as the project.
    with tempfile.TemporaryDirectory(prefix=".tianluo-", dir=base) as tmp:
        for src, target, files, _ in plan:
            stage = Path(tmp) / target.name
            for rel in files:
                (stage / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, stage / rel)
            if contents(stage) != files:
                raise ValueError(f"复制后校验失败 {src}")
        for _, target, _, replacing in plan:
            previous = None
            if replacing:
                if backup is None:
                    backups.mkdir(exist_ok=True)
                    backup = Path(tempfile.mkdtemp(dir=backups, prefix="before-update-"))
                    print(f"备份目录  {backup}")
                previous = backup / target.name
                target.rename(previous)
            try:
                if target.exists() or linked(target):
                    raise ValueError(f"目标已被其他进程创建 {target}")
                (Path(tmp) / target.name).rename(target)
            except BaseException:
                if previous and not target.exists() and not linked(target):
                    previous.rename(target)
                raise
            print(f"已{'更新' if replacing else '安装'}    {target.name}")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="将天罗 Skill 复制到指定项目，无需模型")
    try:
        for path in (SOURCE, SCRIPTS.parent, SCRIPTS, SCRIPTS / "runtime", SCRIPTS / "runtime/adapters"):
            check_directory(path)
        for init in ("runtime/__init__.py", "runtime/adapters/__init__.py"):
            if linked(SCRIPTS / init) or not (SCRIPTS / init).is_file():
                raise ValueError(f"缺少可信的适配器入口 {init}")
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(SCRIPTS))
        from runtime.adapters import catalog
        specs = catalog()
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    parser.add_argument("--adapter", required=True, choices=specs,
                        help="仅选择安装目录，Run 包含全部适配器。" +
                             "、".join(f"{k} ({Path(v.install_dir, 'skills').as_posix()}/)" for k, v in specs.items()))
    parser.add_argument("--project", required=True, help="已有的项目目录")
    parser.add_argument("--only", choices=ENTRIES, nargs="+", default=tuple(ENTRIES), help="仅处理所列 Skill")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读检查，缺失或不一致时返回 1")
    mode.add_argument("--update", action="store_true", help="安装缺少项，备份并替换有差异的同名 Skill")
    args = parser.parse_args()
    if not args.project.strip():
        parser.error("项目目录不能为空")
    try:
        project = Path(args.project).expanduser()
        check_directory(project)
        return install(project.resolve(), args.only, args.check, args.update, specs[args.adapter])
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())

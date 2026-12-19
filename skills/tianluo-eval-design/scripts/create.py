"""Materialize a new, self-contained dataset from confirmed business rules."""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "assets" / "task-template"
FIELDS = {"task_id", "instruction", "rubric", "user", "max_user_replies"}


def validate(cases: list) -> None:
    if not isinstance(cases, list) or not cases:
        raise ValueError("请提供非空 JSON 任务数组")
    seen = set()
    for index, case in enumerate(cases, 1):
        if not isinstance(case, dict) or set(case) - FIELDS:
            raise ValueError(f"第 {index} 条任务字段无效，支持 {sorted(FIELDS)}")
        for key in ("task_id", "instruction", "rubric", "user"):
            if key == "user" and key not in case:
                continue
            value = case.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"第 {index} 条任务缺少非空字符串 {key}")
        name = case["task_id"]
        if name in (".", "..") or "/" in name or "\\" in name or not name.isprintable():
            raise ValueError(f"非法任务目录名 {name!r}")
        if name in seen:
            raise ValueError(f"Task ID 重复: {name}")
        seen.add(name)
        if "max_user_replies" in case:
            value = case["max_user_replies"]
            if "user" not in case or type(value) is not int or value < 1:
                raise ValueError(f"{name}: 仅多轮任务可设置正整数 max_user_replies")


def create(cases: list, output: Path) -> None:
    validate(cases)
    base = (TEMPLATE / "task.toml").read_text(encoding="utf-8")
    template = (TEMPLATE / "tests/eval-skill/SKILL.md.in").read_text(encoding="utf-8")
    output.mkdir(parents=True)  # Never add files to an existing dataset.
    try:
        for case in cases:
            task = output / "tasks" / case["task_id"]
            skill = task / "tests" / "eval-skill"
            skill.mkdir(parents=True)
            (task / "instruction.md").write_text(case["instruction"], encoding="utf-8")
            config = base
            if "user" in case:
                (task / "user.md").write_text(case["user"], encoding="utf-8")
                config += f"\n[tianluo]\nmax_user_replies = {case.get('max_user_replies', 5)}\n"
            (task / "task.toml").write_text(config, encoding="utf-8")
            suffix = hashlib.sha256(case["task_id"].encode("utf-8")).hexdigest()[:12]
            content = template.replace("{{eval_name}}", f"grade-{suffix}")
            (skill / "SKILL.md").write_text(
                content.replace("{{rubric}}", case["rubric"]), encoding="utf-8"
            )
    except BaseException:
        shutil.rmtree(output, ignore_errors=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="从标准输入的 JSON 数组生成新评测集")
    parser.add_argument("--out", required=True, type=Path, help="尚不存在的数据集目录")
    args = parser.parse_args()
    try:
        cases = json.load(sys.stdin)
        create(cases, args.out)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"已创建 {len(cases)} 条任务：{args.out.resolve()}")


if __name__ == "__main__":
    main()

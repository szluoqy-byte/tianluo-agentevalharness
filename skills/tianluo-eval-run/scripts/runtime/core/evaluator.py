"""Only inspect the result protocol, never compute business scores."""

import asyncio
import re
import shutil
from pathlib import Path

from .store import copy_files, is_link, prompt, read, write


def parse_reply(text: str) -> dict:
    """Parse only the verified final reply, never infer a verdict from the number."""
    line = text.strip()
    if len(line.splitlines()) == 1:
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[0].lower() == "insufficient":
            return {"insufficient": fields[1]}
        match = re.fullmatch(r"(pass|fail)\s+([0-9]+(?:\.[0-9]+)?|\.[0-9]+)\s+(.+)", line, re.IGNORECASE)
        if match:
            return {"verdict": match[1].lower(), "reward": float(match[2]), "reason": match[3]}
    raise ValueError("Judge 应回复一行判定、分数和依据，或 insufficient 缺证原因")


def validate(info: dict, mode: str) -> dict:
    if "insufficient" in info:
        reason = info["insufficient"]
        if len(info) != 1 or not isinstance(reason, str) or not reason.strip():
            raise ValueError("缺证说明无效")
        if mode != "rejudge":
            raise ValueError(f"无法核实必要证据：{reason}")
        return {
            "outcome": "INSUFFICIENT_EVIDENCE",
            "reason": reason,
            "evidence_status": "insufficient",
        }
    reward = info.get("reward")
    if type(reward) not in (int, float) or not 0 <= reward <= 1:
        raise ValueError("reward 必须是 0–1 的有限数值")
    verdict = info.get("verdict")
    reason = info.get("reason")
    if verdict not in ("pass", "fail"):
        raise ValueError("评分缺少判定（pass 或 fail）")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("评分缺少依据")
    refs = info.get("evidence", [])
    if not isinstance(refs, list) or any(not isinstance(p, str) for p in refs):
        raise ValueError("evidence 字段必须为字符串列表")
    return {
        "outcome": "COMPLETED",
        "reward": reward,
        "verdict": verdict,
        "reason": reason,
        "evidence_status": "sufficient",
    }


def stage(trial):
    """Give the Judge its own copies, leaving original evidence intact."""
    task = trial.task
    work = trial.cwd("judge")
    work.mkdir(parents=True, exist_ok=True)
    skill = trial.adapter.skill_directory(work, task.eval_name)

    def copy_skill(source, destination):
        # Some host parsers expect "---" at byte zero. Keep raw bytes in the snapshot.
        if Path(source) == task.eval_skill / "SKILL.md":
            text = Path(source).read_text(encoding="utf-8-sig")
            Path(destination).write_text(text, encoding="utf-8", newline="\n")
        else:
            shutil.copy2(source, destination)

    shutil.copytree(task.eval_skill, skill, dirs_exist_ok=True, copy_function=copy_skill)
    evidence = work / "input"
    copy_files(trial.path / "target", evidence)
    output = work / "output"
    output.mkdir(exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Judge 尚未提交，输出目录中已有文件，拒绝复用")
    context = {
        "task_id": task.task_id,
        "trial_id": trial.id,
        "mode": trial.mode,
        "instruction_path": str(evidence / "instruction.md"),
        "response_path": str(evidence / "response.json"),
        "artifacts_path": str(evidence / "artifacts"),
        "evidence_index_path": str(evidence / "evidence.json"),
        "output_dir": str(output),
    }
    if (evidence / "conversation.json").exists():
        context["conversation_path"] = str(evidence / "conversation.json")
    for source, key in (
        (task.path / "solution", "solution_path"),
        (trial.job / "snapshot/shared/references", "shared_references_path"),
    ):
        if source.is_dir():
            destination = evidence / source.name
            copy_files(source, destination)
            context[key] = str(destination)
    write(work / "eval-context.json", context)


async def judge(trial):
    if "judge" not in trial.state["sessions"]:
        await asyncio.to_thread(stage, trial)
    scripted = (trial.task.eval_skill / "scripts/check.py").is_file()
    instructions = (
        "按说明用 eval-context.json 运行 scripts/check.py。保留脚本评分，不复述、不补写、不改分。失败时只报告错误。"
        if scripted else prompt("judge")
    )
    reply = await trial.ask("judge", f"TL_JUDGE\n用原生 Skill 工具加载 {trial.task.eval_name}。{instructions}")
    if not await asyncio.to_thread(
        trial.adapter.verify_skill, trial.state["sessions"]["judge"], trial.turn("judge"), trial.task.eval_name
    ):
        raise ValueError("未核实已从本次快照加载指定 Eval Skill")
    if scripted:
        output = trial.cwd("judge") / "output"
        if is_link(output):
            raise ValueError("Judge 输出目录不能是链接")
        info = read(output / "reward.json")
    else:
        info = parse_reply(reply)
    trial.result.update(validate(info, trial.mode))

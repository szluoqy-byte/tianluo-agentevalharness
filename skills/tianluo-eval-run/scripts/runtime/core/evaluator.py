"""Run the selected Judge Script or Judge Agent and validate its decision."""

import asyncio
import math
import re
import shutil
import uuid
from pathlib import Path

from ..adapters import judge_skill_name
from . import environment
from .store import RecoveryRequired, copy_files, decode, is_link, prompt, read, write


def parse_reply(text: str) -> dict:
    """Apply the same strict JSON decoder as reward.json to the entire final reply."""
    try:
        return decode(text)
    except ValueError as exc:
        raise ValueError(f"Judge 最终回复须为单个 JSON 对象，{exc}") from exc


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
    result = {
        "outcome": "COMPLETED",
        "reward": reward,
        "verdict": verdict,
        "reason": reason,
        "evidence_status": "sufficient",
    }
    if "judge_metrics" in info:
        metrics = info["judge_metrics"]
        if not isinstance(metrics, dict):
            raise ValueError("judge_metrics 必须是 JSON 对象")
        for name, value in metrics.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("judge_metrics 的指标名不能为空")
            if type(value) is int:
                continue  # Avoid converting arbitrarily large integers to float.
            if type(value) is not float or not math.isfinite(value):
                raise ValueError(f"judge_metrics 中的 {name!r} 必须是有限数值")
        result["judge_metrics"] = metrics
    return result


def _stage_judge(trial, work, name):
    task = trial.task
    source_dir = task.judge_dir / "judge-skill"
    if task.grading_mode == "script":
        scripts = work / "tests"
        if copy_files(task.judge_dir, scripts, omit_dir=source_dir):
            raise ValueError("评分资产含无法复制的文件")
        return scripts / "judge.py"

    skill = trial.adapter.skill_directory(work, name)

    def copy_skill(source, destination):
        # Some host parsers expect "---" at byte zero. Keep raw bytes in the snapshot.
        if Path(source) == source_dir / "SKILL.md":
            text = Path(source).read_text(encoding="utf-8-sig")
            # The loader requires exactly one top-level name in the YAML header.
            text = re.sub(r"(?m)^name:.*$", f"name: {name}", text, count=1)
            Path(destination).write_text(text, encoding="utf-8", newline="\n")
        else:
            shutil.copy2(source, destination)

    shutil.copytree(source_dir, skill, dirs_exist_ok=True, copy_function=copy_skill)
    return skill / "SKILL.md"


def stage(trial, name=None):
    """Both scoring paths use private copies and the same evidence context."""
    task = trial.task
    work = trial.cwd("judge")
    if is_link(work) or is_link(work / "output"):
        raise ValueError("评分工作目录和输出目录不能是链接")
    work.mkdir(parents=True, exist_ok=True)
    entry = _stage_judge(trial, work, name)
    evidence = work / "input"
    copy_files(trial.path / "target", evidence)
    output = work / "output"
    output.mkdir(exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("评分尚未开始，输出目录中已有文件，拒绝复用")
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
    return entry


def confirm_judge_script(trial) -> int:
    """A score file alone cannot prove that a previous process exited cleanly."""
    try:
        receipt = read(trial.path / "judge.json")
        if (receipt["run_id"] != trial.state["judge_script_id"]
                or type(receipt["exit_code"]) is not int):
            raise ValueError("评分脚本回执不匹配")
        return receipt["exit_code"]
    except (OSError, ValueError, KeyError) as exc:
        raise RecoveryRequired("无法核实 judge.py 退出回执，禁止重复执行") from exc


async def _judge_script(trial):
    work = trial.cwd("judge")
    if "judge_script_id" in trial.state:
        code = confirm_judge_script(trial)
    else:
        script = await asyncio.to_thread(stage, trial)
        command = [*environment.script_command(script), str(work / "eval-context.json")]
        trial.check_cancel()
        with (trial.path / "judge.log").open("xb") as log:
            trial.state["judge_script_id"] = uuid.uuid4().hex
            trial.checkpoint()
            code = await environment.run_local(
                command, work, log, trial.path / "judge.json",
                check_cancel=trial.check_cancel, run_id=trial.state["judge_script_id"],
            )
    trial.check_cancel()
    if code:
        raise RuntimeError(f"judge.py 退出码 {code}，请查看 judge.log")
    if is_link(work) or is_link(work / "output"):
        raise ValueError("评分输出目录不能是链接")
    return read(work / "output/reward.json")


async def _judge_agent(trial):
    name = judge_skill_name(trial.judge_session_id())
    if "judge" not in trial.state["sessions"]:
        await asyncio.to_thread(stage, trial, name)
    instructions = prompt("judge")
    reply = await trial.ask("judge", f"TL_JUDGE\n用原生 Skill 工具加载 {name}。{instructions}")
    if not await asyncio.to_thread(
        trial.adapter.verify_skill, trial.state["sessions"]["judge"], trial.turn("judge"), name
    ):
        raise ValueError("未核实已从本次快照加载指定 Judge Skill")
    return parse_reply(reply)


async def evaluate(trial):
    scorer = _judge_script if trial.task.grading_mode == "script" else _judge_agent
    info = await scorer(trial)
    trial.result.update(validate(info, trial.mode))

"""Read a Job archive without importing the Run skill or opening evidence."""

import json
import math
import re
import stat
from datetime import datetime
from pathlib import Path

OUTCOMES = {
    "COMPLETED",
    "PREPARE_ERROR",
    "EXECUTION_ERROR",
    "TIMEOUT",
    "EVALUATION_ERROR",
    "CANCELLED",
    "INSUFFICIENT_EVIDENCE",
}
CLEANUP = {"pending", "skipped", "succeeded", "failed", "blocked"}
TRIAL_FIELDS = (
    "task_id", "trial_id", "repeat_index", "phase", "outcome", "verdict", "reward",
    "grading_mode", "cleanup_status", "error", "evidence_status", "reply_count", "stop_reason",
)
DURATIONS = ("target_duration_sec", "user_duration_sec", "judge_duration_sec", "total_duration_sec")


def require(test, source, field):
    if not test:
        raise ValueError(f"{source} · {field} 缺失、格式错误或与计划不符")


def number(value):
    # Run accepts integers outside the range of a float, but never booleans.
    return type(value) is int or (type(value) is float and math.isfinite(value))


def check(data, source, **fields):
    require(isinstance(data, dict), source, "JSON 对象")
    for key, types in fields.items():
        require(
            key in data and type(data[key]) in (types if isinstance(types, tuple) else (types,)),
            source,
            key,
        )
        if key.endswith("_at"):
            try:
                datetime.fromisoformat(data[key])
            except ValueError:
                raise ValueError(f"{source} · {key} 不是 ISO 8601 时间") from None


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的 JSON 字段 {key}")
        result[key] = value
    return result


def invalid_number(value):
    raise ValueError(f"非法 JSON 数值 {value}")


def safe(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    # The Windows name-surrogate bit includes junctions, even on Python 3.11.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
        raise ValueError(f"结果路径不能是符号链接或目录联接 · {path}")
    return path


def read(path, **fields):
    if not safe(path).is_file():
        raise ValueError(f"缺少标准结果文件 · {path}")
    try:
        # json detects UTF-8 and the BOM on Windows PowerShell's UTF-16 files.
        data = json.loads(path.read_bytes(), object_pairs_hook=unique, parse_constant=invalid_number)
    except ValueError as exc:
        raise ValueError(f"{path} · {exc}") from exc
    check(data, path, **fields)
    return data


def identifier(value):
    stem = value.partition(".")[0].rstrip(" ").upper()
    return (
        bool(value.strip())
        and not value.endswith((" ", "."))
        and not re.search(r'[/\\:*?"<>|\x00-\x1f]', value)
        and not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", stem)
    )


def metrics(data, path):
    check(data, path, token_usage=dict, actual_models=dict)
    for name in DURATIONS:
        value = data.get(name)
        require(value is None or (number(value) and value >= 0), path, name)
    for role, names in data["actual_models"].items():
        require(
            role in ("target", "user", "judge")
            and isinstance(names, list)
            and all(isinstance(name, str) and name.strip() for name in names),
            path, "actual_models",
        )
    return {name: data.get(name) for name in (*DURATIONS, "token_usage", "actual_models")}


def load_trial(trial, job_id, mode):
    path = trial / "result.json"
    text = (str, type(None))
    data = read(
        path,
        job_id=str,
        task_id=str,
        trial_id=str,
        repeat_index=int,
        phase=str,
        outcome=text,
        verdict=text,
        reward=(int, float, type(None)),
        cleanup_status=str,
        error=(dict, type(None)),
        evidence_path=text,
        metrics=dict,
        updated_at=str,
    )
    require(
        data["job_id"] == job_id
        and data["task_id"] == trial.parent.name
        and data["trial_id"] == trial.name == f"trial-{data['repeat_index']:03d}",
        path,
        "job_id / task_id / trial_id / repeat_index",
    )
    outcome = data["outcome"]
    require(
        outcome in OUTCOMES or (outcome is None and data["phase"] != "TERMINAL"), path, "outcome"
    )
    require(data["cleanup_status"] in CLEANUP, path, "cleanup_status")
    require(data.get("grading_mode") in (None, "script", "judge"), path, "grading_mode")
    if outcome == "COMPLETED":
        reward = data["reward"]
        require(number(reward) and 0 <= reward <= 1, path, "reward")
        require(data["verdict"] in {"pass", "fail"}, path, "verdict")
    else:
        require(
            data["verdict"] is None and data["reward"] is None, path, "异常不能附带业务判定或评分"
        )
    if outcome == "INSUFFICIENT_EVIDENCE":
        require(mode == "rejudge", path, "仅重评允许 INSUFFICIENT_EVIDENCE")
    if mode == "rejudge":
        status = data.get("evidence_status")
        require(status in ("sufficient", "insufficient", "unknown"), path, "evidence_status")
        if outcome in {"COMPLETED", "INSUFFICIENT_EVIDENCE"}:
            require(
                status == ("sufficient" if outcome == "COMPLETED" else "insufficient"),
                path,
                "evidence_status / outcome",
            )
    replies = data.get("reply_count")
    require(replies is None or (type(replies) is int and replies >= 0), path, "reply_count")
    require(
        data.get("stop_reason") is None or type(data["stop_reason"]) is str, path, "stop_reason"
    )

    # Only link to this Trial's own JSON index. Never follow an arbitrary path supplied by a model.
    link = data["evidence_path"]
    if link is not None:
        expected = Path("trials", trial.parent.name, trial.name, "target", "evidence.json")
        require(link == expected.as_posix(), path, "evidence_path")
        if not safe(safe(trial / "target") / "evidence.json").is_file():
            link = None

    if outcome in {"COMPLETED", "INSUFFICIENT_EVIDENCE"}:
        reason = data.get("reason")
        require(isinstance(reason, str) and reason.strip(), path, "reason")
    else:
        reason = (data["error"] or {}).get("message")
    if data["phase"] != "TERMINAL":
        reason = data.get("recovery_reason") or reason
    require(reason is None or type(reason) is str, path, "reason")
    row = {k: data.get(k) for k in TRIAL_FIELDS}
    if "judge_metrics" in data:
        check(data, path, judge_metrics=dict)
        for name, value in data["judge_metrics"].items():
            require(name.strip() and number(value), path, f"judge_metrics[{name!r}]")
        row["judge_metrics"] = data["judge_metrics"]
    return dict(row, evidence_path=link, reason=reason, metrics=metrics(data["metrics"], path))


def pending(task, repeat, mode):
    return dict(
        dict.fromkeys(TRIAL_FIELDS),
        task_id=task,
        repeat_index=repeat,
        phase="PENDING",
        metrics={},
        reason="尚无落盘结果",
        cleanup_status="pending",
        evidence_path=None,
        evidence_status="unknown" if mode == "rejudge" else None,
    )


def load_job(root):
    manifest = read(
        root / "manifest.json", job_id=str, runtime_type=str, runtime_version=str,
        tasks=list, created_at=str, repeat=int, mode=str, model=(str, type(None)),
    )
    require(manifest["repeat"] > 0, "manifest.json", "repeat")
    require(manifest["mode"] in {"full", "rejudge"}, "manifest.json", "mode")
    status = read(root / "status.json", job_id=str, state=str, planned=int, terminal=int)
    require(manifest["job_id"] == status["job_id"], root, "job_id")
    require(
        0 <= status["terminal"] <= status["planned"] == len(manifest["tasks"]) * manifest["repeat"],
        "status.json",
        "planned / terminal",
    )
    tasks = {}
    names = set()
    for task in manifest["tasks"]:
        check(task, "manifest.json", task_id=str, input_hash=str, eval_hash=str)
        name = task["task_id"]
        require(identifier(name) and name.casefold() not in names, "manifest.json", "task_id")
        names.add(name.casefold())
        tasks[name] = {k: task[k] for k in ("input_hash", "eval_hash")}

    # Use persisted results, not the potentially stale counters from status.json.
    records = {
        (task, repeat): None
        for task in sorted(tasks)
        for repeat in range(1, manifest["repeat"] + 1)
    }
    trials = safe(root / "trials")
    for task_dir in trials.iterdir() if trials.exists() else ():
        if not safe(task_dir).is_dir():
            continue
        for trial in task_dir.iterdir():
            if not safe(trial).is_dir() or not safe(trial / "result.json").exists():
                continue
            require(identifier(trial.name), trial, "trial_id")
            row = load_trial(trial, manifest["job_id"], manifest["mode"])
            key = row["task_id"], row["repeat_index"]
            require(
                key in records and records[key] is None,
                trial,
                "task_id / repeat_index 重复或不在计划中",
            )
            records[key] = row

    rows = [
        row or pending(task, repeat, manifest["mode"])
        for (task, repeat), row in records.items()
    ]
    # Only publish the fields needed for analysis. Keep paths and CLI identity private.
    metadata = {k: manifest.get(k) for k in (
        "job_id", "runtime_type", "runtime_version", "created_at", "parent_job_id", "mode", "model", "repeat",
    )}
    if "parent_planned" in manifest:
        check(manifest, "manifest.json", parent_planned=int, parent_job_id=str)
        parent = manifest["parent_planned"]
        require(
            manifest["mode"] == "rejudge" and parent >= len(rows) and parent % manifest["repeat"] == 0,
            "manifest.json", "parent_planned",
        )
        metadata["parent_planned"] = parent
    return dict(metadata, state=status["state"], tasks=tasks, trials=rows)

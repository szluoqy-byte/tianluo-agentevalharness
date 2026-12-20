"""Read a versioned Job archive without importing the Run skill or opening evidence."""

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
DURATIONS = ("target_duration_sec", "user_duration_sec", "judge_duration_sec", "total_duration_sec")


def require(test, source, field):
    if not test:
        raise ValueError(f"{source} · {field} 缺失、格式错误或与计划不符")


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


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


def read(path):
    if not safe(path).is_file():
        raise ValueError(f"缺少标准结果文件 · {path}")
    try:
        raw = path.read_bytes()
        # PowerShell 5.1 can leave UTF-16LE with BOM in the Judge's original output.
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        data = json.loads(
            raw.decode(encoding),
            object_pairs_hook=unique,
            parse_constant=invalid_number,
        )
    except ValueError as exc:
        raise ValueError(f"{path} · {exc}") from exc
    require(isinstance(data, dict), path, "JSON 对象")
    return data


def identifier(value):
    stem = value.partition(".")[0].rstrip(" ").upper()
    return (
        bool(value.strip())
        and not value.endswith((" ", "."))
        and not re.search(r'[/\\:*?"<>|\x00-\x1f]', value)
        and not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", stem)
    )


def load_metrics(trial):
    path = safe(trial / "metrics.json")
    if not path.exists():
        return {}
    data = read(path)
    count = (int, float, type(None))
    check(
        data,
        path,
        target_duration_sec=count,
        judge_duration_sec=count,
        total_duration_sec=count,
        token_usage=(dict, type(None)),
    )
    for name in DURATIONS:
        value = data.get(name)
        require(value is None or (number(value) and value >= 0), path, name)
    metrics = {name: data.get(name) for name in (*DURATIONS, "token_usage")}
    if "actual_models" in data:
        models = data["actual_models"]
        require(isinstance(models, dict), path, "actual_models")
        for role, names in models.items():
            require(
                role in ("target", "user", "judge")
                and isinstance(names, list)
                and all(isinstance(name, str) and name.strip() for name in names),
                path,
                "actual_models",
            )
        metrics["actual_models"] = models
    return metrics


def load_trial(trial, job_id, mode):
    path = trial / "result.json"
    data = read(path)
    text = (str, type(None))
    check(
        data,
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
        updated_at=str,
    )
    require(
        data["job_id"] == job_id
        and data["task_id"] == trial.parent.name
        and data["trial_id"] == trial.name,
        path,
        "job_id / task_id / trial_id",
    )
    outcome = data["outcome"]
    require(
        outcome in OUTCOMES or (outcome is None and data["phase"] != "TERMINAL"), path, "outcome"
    )
    require(data["cleanup_status"] in CLEANUP, path, "cleanup_status")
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
        link = link.replace("\\", "/")
        expected = Path("trials", trial.parent.name, trial.name, "target", "evidence.json")
        require(link == expected.as_posix(), path, "evidence_path")
        if not safe(safe(trial / "target") / "evidence.json").is_file():
            link = None

    error = data["error"] or {}
    reason = data.get("reason") or error.get("message") or error.get("reason")
    if not reason and outcome in {"COMPLETED", "INSUFFICIENT_EVIDENCE"}:
        filename = "reward-details.json" if outcome == "COMPLETED" else "insufficient-evidence.json"
        details = safe(safe(trial / "verifier") / filename)
        if details.is_file():
            reason = read(details).get("reason")
    require(reason is None or type(reason) is str, path, "reason")
    row = {
        k: data.get(k)
        for k in (
            "task_id",
            "trial_id",
            "repeat_index",
            "phase",
            "outcome",
            "verdict",
            "reward",
            "cleanup_status",
            "error",
            "evidence_status",
            "reply_count",
            "stop_reason",
        )
    }
    return dict(row, evidence_path=link, reason=reason, metrics=load_metrics(trial))


def load_job(root):
    manifest = read(root / "manifest.json")
    check(
        manifest,
        "manifest.json",
        protocol_version=str,
        job_id=str,
        runtime_type=str,
        adapter_version=str,
        tasks=list,
        created_at=str,
    )
    if "runtime_version" in manifest:
        check(manifest, "manifest.json", runtime_version=str)
    version = manifest["protocol_version"]
    require(re.fullmatch(r"1(?:\.\d+)*", version), "manifest.json", f"不支持的协议版本 {version}")
    config = read(root / "config.json")
    check(
        config,
        "config.json",
        job_id=str,
        tasks_path=str,
        workspace=str,
        target_concurrency=int,
        judge_concurrency=int,
        repeat=int,
        mode=str,
    )
    for key in ("repeat", "target_concurrency", "judge_concurrency"):
        require(config[key] > 0, "config.json", key)
    require(config["mode"] in {"full", "rejudge"}, "config.json", "mode")
    status = read(root / "status.json")
    check(
        status,
        "status.json",
        job_id=str,
        state=str,
        planned=int,
        terminal=int,
        phase_counts=dict,
        updated_at=str,
        report_state=str,
    )
    require(manifest["job_id"] == config["job_id"] == status["job_id"], root, "job_id")
    require(
        0 <= status["terminal"] <= status["planned"] == len(manifest["tasks"]) * config["repeat"],
        "status.json",
        "planned / terminal",
    )
    tasks = {}
    names = set()
    for task in manifest["tasks"]:
        check(task, "manifest.json", task_id=str, input_hash=str, eval_hash=str, snapshot_path=str)
        name = task["task_id"]
        require(identifier(name) and name.casefold() not in names, "manifest.json", "task_id")
        names.add(name.casefold())
        tasks[name] = {k: task[k] for k in ("input_hash", "eval_hash")}

    # Use persisted results, not the potentially stale counters from status.json.
    records = {}
    trials = safe(root / "trials")
    for task_dir in trials.iterdir() if trials.exists() else ():
        if not safe(task_dir).is_dir():
            continue
        for trial in task_dir.iterdir():
            if not safe(trial).is_dir() or not safe(trial / "result.json").exists():
                continue
            require(identifier(trial.name), trial, "trial_id")
            row = load_trial(trial, manifest["job_id"], config["mode"])
            key = row["task_id"], row["repeat_index"]
            require(
                key[0] in tasks and 1 <= key[1] <= config["repeat"] and key not in records,
                trial,
                "task_id / repeat_index 重复或不在计划中",
            )
            records[key] = row

    rows = []
    for name in sorted(tasks):
        for repeat in range(1, config["repeat"] + 1):
            rows.append(
                records.get(
                    (name, repeat),
                    {
                        "task_id": name,
                        "repeat_index": repeat,
                        "trial_id": None,
                        "phase": "PENDING",
                        "outcome": None,
                        "verdict": None,
                        "reward": None,
                        "metrics": {},
                        "reason": "尚无落盘结果",
                        "cleanup_status": "pending",
                        "evidence_path": None,
                        "evidence_status": "unknown" if config["mode"] == "rejudge" else None,
                        "error": None,
                        "reply_count": None,
                        "stop_reason": None,
                    },
                )
            )
    metadata = {
        k: manifest.get(k)
        for k in (
            "job_id",
            "runtime_type",
            "runtime_version",
            "adapter_version",
            "protocol_version",
            "created_at",
            "parent_job_id",
        )
    }
    # Retain the configured model name, never copy provider settings or credentials.
    model_config = manifest.get("model_config")
    if isinstance(model_config, dict) and isinstance(model_config.get("model"), str):
        metadata["model"] = model_config["model"]
    return dict(metadata, mode=config["mode"], state=status["state"], tasks=tasks, trials=rows)

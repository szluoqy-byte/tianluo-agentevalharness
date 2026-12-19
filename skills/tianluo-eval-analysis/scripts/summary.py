"""Metrics are derived once. HTML and Markdown only format this result."""

from collections import Counter, defaultdict
from statistics import fmean

from protocol import DURATIONS

ISOLATION = (
    "评测面向可信任务。Target、模拟用户与 Judge 分开使用会话和工作目录。"
    "文件系统访问权限与 Memory 隔离未经本报告验证。共享业务环境的状态与冲突由使用者负责。"
)


def ratio(a, b):
    return a / b if b else None


def delta(old, new):
    return new - old if old is not None and new is not None else None


def stats(values):
    values = sorted(v for v in values if v is not None)
    n = len(values)
    return {
        "count": n,
        "sum": sum(values) if n else None,
        "mean": fmean(values) if n else None,
        "p95": values[(95 * n + 99) // 100 - 1] if n else None,
    }


def tokens(usage, prefix=""):
    for key, value in (usage or {}).items():
        if isinstance(value, dict):
            yield from tokens(value, f"{prefix}{key}.")
        elif type(value) is int and value >= 0:
            yield prefix + key, value


def valid(row):
    return row["phase"] == "TERMINAL" and row["outcome"] == "COMPLETED"


def summarize(job):
    rows = job["trials"]
    terminal = [r for r in rows if r["phase"] == "TERMINAL"]
    scored = [r for r in terminal if valid(r)]
    passed = sum(r["verdict"] == "pass" for r in scored)
    count, n = len(scored), len(rows)
    # A session can finish and report its models before the Trial reaches TERMINAL.
    models = defaultdict(list)
    for row in rows:
        for role, names in row["metrics"].get("actual_models", {}).items():
            models[role].extend(names)
    usage = defaultdict(list)
    for row in terminal:
        for key, value in tokens(row["metrics"].get("token_usage")):
            usage[key].append(value)
    result = dict(
        job,
        planned=n,
        terminal=len(terminal),
        partial=len(terminal) < n,
        isolation_note=ISOLATION,
        passed=passed,
        failed=count - passed,
        valid=count,
        overall_pass_rate=ratio(passed, n),
        valid_pass_rate=ratio(passed, count),
        valid_evaluation_rate=ratio(count, n),
        completion_rate=ratio(len(terminal), n),
        average_reward=fmean(r["reward"] for r in scored) if count else None,
        exceptions=dict(Counter(r["outcome"] for r in terminal if not valid(r))),
        cleanup_failures=sum(r["cleanup_status"] == "failed" for r in terminal),
        durations={key: stats(r["metrics"].get(key) for r in terminal) for key in DURATIONS},
        token_usage={key: stats(values) for key, values in sorted(usage.items())},
        actual_models={role: list(dict.fromkeys(names)) for role, names in models.items() if names},
    )
    if job["mode"] == "rejudge":
        evidence = Counter(r["evidence_status"] for r in rows)
        result["rejudge"] = {
            "coverage": ratio(evidence["sufficient"], n),
            **{k: evidence[k] for k in ("sufficient", "insufficient", "unknown")},
        }
    return result


def exclusion(a, b, old_tasks, new_tasks):
    if a is None:
        return "added"
    if b is None:
        return "missing"
    old, new = old_tasks[a["task_id"]], new_tasks[b["task_id"]]
    if any(not version.strip() for version in (*old.values(), *new.values())):
        return "unknown_version"
    if old["input_hash"] != new["input_hash"]:
        return "input_changed" if old["eval_hash"] == new["eval_hash"] else "both_changed"
    if old["eval_hash"] != new["eval_hash"]:
        return "eval_changed"
    if not valid(a) or not valid(b):
        return "no_valid_result"
    return None


def compare(old, new):
    def index(job):
        return {(r["task_id"], r["repeat_index"]): r for r in job["trials"]}

    before, after = index(old), index(new)
    pairs = []
    rejected, transitions = Counter(), Counter()
    old_pass = new_pass = 0
    diffs = []
    for task, number in sorted(before.keys() | after.keys()):
        a, b = before.get((task, number)), after.get((task, number))
        reason = exclusion(a, b, old["tasks"], new["tasks"])
        pair = {
            "task_id": task,
            "repeat_index": number,
            "excluded_reason": reason,
            "transition": None,
            "reward_delta": None,
        }
        for label, row in (("baseline", a), ("candidate", b)):
            pair[label] = (
                None
                if row is None
                else (
                    row["verdict"].upper()
                    if valid(row)
                    else row["outcome"]
                    if row["phase"] == "TERMINAL"
                    else row["phase"]
                )
            )
        if reason:
            rejected[reason] += 1
        else:
            old_pass += a["verdict"] == "pass"
            new_pass += b["verdict"] == "pass"
            pair["reward_delta"] = delta(a["reward"], b["reward"])
            pair["transition"] = a["verdict"] + "_to_" + b["verdict"]
            transitions[pair["transition"]] += 1
            diffs.append(pair["reward_delta"])
        pairs.append(pair)
    n = len(diffs)
    keys = (
        "overall_pass_rate",
        "valid_pass_rate",
        "valid_evaluation_rate",
        "completion_rate",
        "average_reward",
    )
    return {
        "kind": "comparison",
        "baseline": old,
        "candidate": new,
        "isolation_note": ISOLATION,
        "overall_delta": {k: delta(old[k], new[k]) for k in keys},
        "paired": {
            "count": n,
            "union": len(pairs),
            "coverage": ratio(n, len(pairs)),
            "baseline_passed": old_pass,
            "candidate_passed": new_pass,
            "baseline_pass_rate": ratio(old_pass, n),
            "candidate_pass_rate": ratio(new_pass, n),
            "pass_rate_delta": ratio(new_pass - old_pass, n),
            "average_reward_delta": fmean(diffs) if n else None,
            "transitions": {
                f"{a}_to_{b}": transitions[f"{a}_to_{b}"]
                for a in ("pass", "fail")
                for b in ("pass", "fail")
            },
            "exclusions": dict(rejected),
        },
        "pairs": pairs,
    }

"""Metrics are derived once. HTML and Markdown only format this result."""

from collections import Counter, defaultdict
from fractions import Fraction
from math import comb
from statistics import fmean, pstdev

from protocol import DURATIONS

ISOLATION = (
    "评测面向可信任务。各 Agent 使用独立会话和工作目录，评分脚本在本机运行。"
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


def metric_mean(total, count):
    """Divide exact totals only once, including for a difference of paired means."""
    if not count:
        return None
    value = total / count
    if value.denominator == 1:
        return value.numerator
    try:
        return float(value)
    except OverflowError:
        # A fractional result outside the float range cannot be emitted as a JSON number.
        return None


def deviation(values):
    """Describe observed dispersion only when at least two values are available."""
    if len(values) < 2:
        return None
    try:
        return pstdev(values)
    except OverflowError:
        return None


def judge_stats(scored, *, per_task=False):
    values, tasks = defaultdict(list), defaultdict(set)
    for row in scored:
        for name, value in row.get("judge_metrics", {}).items():
            values[name].append(value)
            tasks[name].add(row["task_id"])
    return {
        name: {
            **({"stddev": deviation(samples)} if per_task else {"task_count": len(tasks[name])}),
            "count": len(samples),
            "mean": metric_mean(sum(map(Fraction, samples)), len(samples)),
            "min": min(samples),
            "max": max(samples),
        }
        for name, samples in sorted(values.items())
    }


def pass_rates(repeat, successes):
    """HumanEval pass@k and tau-bench pass^k, averaged over fully scored tasks."""
    frequencies = Counter(successes)
    size = sum(frequencies.values())
    rates = []
    for k in range(1, repeat + 1):
        # Each task has the same number of k-subsets. Count them without enumerating them.
        total = size * comb(repeat, k)
        none = sum(weight * comb(repeat - c, k) for c, weight in frequencies.items())
        all_k = sum(weight * comb(c, k) for c, weight in frequencies.items())
        rates.append({"k": k, "pass_at_k": ratio(total - none, total), "pass_hat_k": ratio(all_k, total)})
    return rates


def stability(job, scored):
    repeat = job["repeat"]
    grouped = defaultdict(list)
    for row in scored:
        grouped[row["task_id"]].append(row)
    tasks = {}
    counts = Counter()
    successes = []
    for name in sorted(job["tasks"]):
        rows = grouped[name]
        rewards = [r["reward"] for r in rows]
        passed = sum(r["verdict"] == "pass" for r in rows)
        if len(rows) < repeat:
            state = "incomplete"
        else:
            state = "all_pass" if passed == repeat else "all_fail" if not passed else "mixed"
            successes.append(passed)
        counts[state] += 1
        tasks[name] = {
            "status": state,
            "valid": len(rows),
            "passed": passed,
            "pass_rate": ratio(passed, len(rows)),
            "average_reward": fmean(rewards) if rewards else None,
            "reward_stddev": deviation(rewards),
            "judge_metrics": judge_stats(rows, per_task=True),
        }
    complete = len(successes)
    return {
        "task_count": len(tasks),
        "complete": complete,
        "incomplete": counts["incomplete"],
        "all_pass": counts["all_pass"],
        "all_fail": counts["all_fail"],
        "mixed": counts["mixed"],
        "all_pass_rate": ratio(counts["all_pass"], complete),
        "all_fail_rate": ratio(counts["all_fail"], complete),
        "mixed_rate": ratio(counts["mixed"], complete),
        "by_k": pass_rates(repeat, successes),
        "tasks": tasks,
    }


def paired_stability(old, new, pairs):
    """Use the same complete, version-matched tasks on both sides of every k."""
    repeat = old["repeat"]
    matched = Counter(p["task_id"] for p in pairs if p["excluded_reason"] is None)
    common = [name for name, count in matched.items() if count == repeat]

    def rates(job):
        tasks = job["stability"]["tasks"]
        return pass_rates(repeat, (tasks[name]["passed"] for name in common))

    changes = []
    for a, b in zip(rates(old), rates(new), strict=True):
        row = {"k": a["k"]}
        for key in ("pass_at_k", "pass_hat_k"):
            row[f"baseline_{key}"] = a[key]
            row[f"candidate_{key}"] = b[key]
            row[f"{key}_delta"] = delta(a[key], b[key])
        changes.append(row)
    return {"task_count": len(common), "by_k": changes}


def paired_judge_stats(samples):
    """A metric can be absent on either side of an otherwise valid trial pair."""
    baseline = candidate = Fraction()
    count = baseline_only = candidate_only = 0
    for a, b in samples:
        if b is None:
            baseline_only += 1
        elif a is None:
            candidate_only += 1
        else:
            baseline += Fraction(a)
            candidate += Fraction(b)
            count += 1
    return {
        "count": count,
        "baseline_only": baseline_only,
        "candidate_only": candidate_only,
        "baseline_mean": metric_mean(baseline, count),
        "candidate_mean": metric_mean(candidate, count),
        "mean_delta": metric_mean(candidate - baseline, count),
    }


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
            if job["mode"] != "rejudge" or role == "judge":
                models[role].extend(names)
    usage = defaultdict(list)
    for row in terminal:
        for key, value in tokens(row["metrics"].get("token_usage")):
            usage[key].append(value)
    result = dict(
        job,
        planned=n,
        terminal=len(terminal),
        partial=len(terminal) < n or job["state"] not in {"FINISHED", "CANCELLED"},
        isolation_note=ISOLATION,
        passed=passed,
        failed=count - passed,
        valid=count,
        grading_modes=dict(Counter(r["grading_mode"] for r in terminal if r.get("grading_mode"))),
        overall_pass_rate=ratio(passed, n),
        valid_pass_rate=ratio(passed, count),
        valid_evaluation_rate=ratio(count, n),
        completion_rate=ratio(len(terminal), n),
        average_reward=fmean(r["reward"] for r in scored) if count else None,
        judge_metrics=judge_stats(scored),
        exceptions=dict(Counter(r["outcome"] for r in terminal if not valid(r))),
        cleanup_failures=sum(r["cleanup_status"] == "failed" for r in terminal),
        durations={key: stats(r["metrics"].get(key) for r in terminal) for key in DURATIONS},
        token_usage={key: stats(values) for key, values in sorted(usage.items())},
        actual_models={role: list(dict.fromkeys(names)) for role, names in models.items() if names},
    )
    if job["repeat"] > 1:
        result["stability"] = stability(job, scored)
    if job["mode"] == "rejudge":
        evidence = Counter(r["evidence_status"] for r in rows)
        result["rejudge"] = {
            "coverage": ratio(evidence["sufficient"], n),
            **{k: evidence[k] for k in ("sufficient", "insufficient", "unknown")},
        }
        if "parent_planned" in result:
            result["rejudge"].update(selected=n, parent_planned=result.pop("parent_planned"))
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


def trial_state(row):
    if row is None:
        return None
    if row["phase"] != "TERMINAL":
        return row["phase"]
    return (row["verdict"] or row["outcome"]).upper()


def compare(old, new):
    def index(job):
        return {(r["task_id"], r["repeat_index"]): r for r in job["trials"]}

    before, after = index(old), index(new)
    forward = new["mode"] == "rejudge" and new["parent_job_id"] == old["job_id"]
    reverse = old["mode"] == "rejudge" and old["parent_job_id"] == new["job_id"]
    scoped = before.keys() != after.keys() and any(
        job.get("rejudge", {}).get("parent_planned", 0) > job["planned"] for job in (old, new)
    )
    pairs = []
    rejected, transitions = Counter(), Counter()
    rule_transitions, rule_diffs = Counter(), []
    old_pass = new_pass = 0
    diffs = []
    metric_pairs = defaultdict(list)
    for task, number in sorted(before.keys() | after.keys()):
        a, b = before.get((task, number)), after.get((task, number))
        reason = exclusion(a, b, old["tasks"], new["tasks"])
        if scoped and ((forward and b is None) or (reverse and a is None)):
            reason = "not_selected"
        pair = {
            "task_id": task,
            "repeat_index": number,
            "baseline": trial_state(a),
            "candidate": trial_state(b),
            "excluded_reason": reason,
            "transition": None,
            "reward_delta": None,
        }
        if reason:
            rejected[reason] += 1
            if reason == "eval_changed" and (forward or reverse) and valid(a) and valid(b):
                rule_transitions[a["verdict"] + "_to_" + b["verdict"]] += 1
                rule_diffs.append(delta(a["reward"], b["reward"]))
        else:
            old_pass += a["verdict"] == "pass"
            new_pass += b["verdict"] == "pass"
            pair["reward_delta"] = delta(a["reward"], b["reward"])
            pair["transition"] = a["verdict"] + "_to_" + b["verdict"]
            transitions[pair["transition"]] += 1
            diffs.append(pair["reward_delta"])
            left, right = a.get("judge_metrics", {}), b.get("judge_metrics", {})
            for name in left.keys() | right.keys():
                metric_pairs[name].append((left.get(name), right.get(name)))
        pairs.append(pair)
    n = len(diffs)
    keys = (
        "overall_pass_rate",
        "valid_pass_rate",
        "valid_evaluation_rate",
        "completion_rate",
        "average_reward",
    )
    result = {
        "kind": "comparison",
        "baseline": old,
        "candidate": new,
        "isolation_note": ISOLATION,
        "overall_delta": {k: None if scoped else delta(old[k], new[k]) for k in keys},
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
            "judge_metrics": {
                name: paired_judge_stats(samples) for name, samples in sorted(metric_pairs.items())
            },
            "transitions": {
                f"{a}_to_{b}": transitions[f"{a}_to_{b}"]
                for a in ("pass", "fail")
                for b in ("pass", "fail")
            },
            "exclusions": dict(rejected),
        },
        "pairs": pairs,
    }
    if old["repeat"] == new["repeat"] and old["repeat"] > 1:
        result["paired"]["stability"] = paired_stability(old, new, pairs)
    if scoped:
        result["scope_note"] = "重评选取的试次范围不同，省略总体差值。"
    if (forward or reverse) and rejected["eval_changed"]:
        result["rule_changes"] = {
            "count": len(rule_diffs),
            "unscored": rejected["eval_changed"] - len(rule_diffs),
            "transitions": dict(rule_transitions),
            "average_reward_delta": fmean(rule_diffs) if rule_diffs else None,
        }
    return result

"""Format the same offline tables as Markdown and self-contained HTML."""

import html
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

CSS = Path(__file__).resolve().parents[1] / "assets" / "report.css"
ROLES = {"target": "Target", "user": "模拟用户", "judge": "Judge"}
GRADING = {"script": "脚本", "judge": "Judge Agent"}
STABILITY = {"all_pass": "始终通过", "all_fail": "始终失败", "mixed": "判定波动", "incomplete": "样本不完整"}
RATES = {
    "overall_pass_rate": "总体通过率",
    "valid_pass_rate": "有效通过率",
    "valid_evaluation_rate": "有效评估率",
    "completion_rate": "完成率",
    "average_reward": "平均分",
}
EXCLUSIONS = {
    "added": "新增",
    "missing": "缺失",
    "not_selected": "未选入本次重评",
    "unknown_version": "无法核实版本",
    "input_changed": "任务变化",
    "eval_changed": "评分规则变化",
    "both_changed": "任务与评分规则变化",
    "no_valid_result": "缺少有效评分",
}


def fmt(value, *, percent=False, diff=False):
    if value is None:
        return "N/A"
    sign = "+" if diff and value else ""
    if percent:
        return f"{value * 100:{sign}.1f}" + (" 个百分点" if diff else "%")
    return f"{value:{sign}.4f}".rstrip("0").rstrip(".")


def pct(value):
    return fmt(value, percent=True)


def metric_value(value, *, diff=False):
    # Custom units are unknown. Keep integers intact and small values visible.
    if value is None:
        return "N/A"
    sign = "+" if diff and value else ""
    return f"{value:{sign}.6g}" if type(value) is float else f"{value:{sign}}"


def evidence_link(root, path, output):
    if not path:
        return None
    try:
        rel = Path(os.path.relpath(root / path, output)).as_posix()
    except ValueError:
        # Across Windows volumes, keep paths local to the candidate Job.
        return f"对照 Job 内的 {path}"
    return ("证据索引", quote(rel, safe="/"))


@dataclass(frozen=True)
class Probability:
    value: float | None


def cell(value, web):
    if isinstance(value, Probability):
        label = pct(value.value)
        if not web or value.value is None:
            return label
        return (f'<span class="probability"><span aria-hidden="true">'
                f'<i style="width:{value.value * 100:.3f}%"></i></span>{label}</span>')
    if isinstance(value, dict):
        # Keep all of a trial's metrics in one column, even with disjoint metric sets.
        entries = [cell(f"{name}={v}", web) for name, v in sorted(value.items())]
        if not entries:
            return "N/A"
        if not web:
            return " · ".join(entries)
        lines = "<br>".join(entries)
        if len(entries) > 3:
            lines = f"<details><summary>{len(entries)} 项指标</summary>{lines}</details>"
        return f'<div class="judge-metrics">{lines}</div>'
    if isinstance(value, tuple):
        title, url = value
        if web:
            return f'<a href="{html.escape(url)}">{html.escape(title)}</a>'
        return f"[{title}]({url})"
    escaped = html.escape("N/A" if value is None else str(value))
    if web:
        if escaped == "PASS":
            return '<span class="ok">PASS</span>'
        if escaped.endswith("_ERROR") or escaped in {"FAIL", "TIMEOUT", "failed"}:
            return f'<span class="bad">{escaped}</span>'
        return escaped
    # Escape Markdown markup, but keep in-word underscores in searchable metric names.
    return re.sub(
        r"[\\|`*{}\[\]()!~#]|(?<!\w)_|_(?!\w)",
        lambda match: f"&#{ord(match[0])};",
        " ".join(escaped.splitlines()),
    )


class Document:
    def __init__(self, title):
        self.title = title
        self.md = [f"# {title}"]
        self.web = [f"<h1>{title}</h1>"]

    def block(self, content, tag="p"):
        self.md.append({"h2": "## ", "h3": "### "}.get(tag, "") + cell(content, False))
        self.web.append(f"<{tag}>{cell(content, True)}</{tag}>")

    def table(self, headings, rows):
        md, web = [], ['<div class="scroll"><table>']
        for i, row in enumerate([headings, *rows]):
            tag = "td" if i else "th"
            md.append("| " + " | ".join(cell(v, False) for v in row) + " |")
            web.append("<tr>" + "".join(f"<{tag}>{cell(v, True)}</{tag}>" for v in row) + "</tr>")
            if i == 0:
                md.append("|" + "---|" * len(headings))
        self.md.append("\n".join(md))
        self.web.append("".join(web) + "</table></div>")

    def render(self):
        page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{self.title} · 天罗</title>
<style>{CSS.read_text(encoding="utf-8-sig")}</style></head>
<body><main>{"".join(self.web)}</main></body></html>"""
        return "\n\n".join(self.md) + "\n", page + "\n"


def counts(items):
    return "　·　".join(f"{key} {n}" for key, n in items.items())


def describe_stability(doc, job):
    s, repeat = job["stability"], job["repeat"]
    doc.block("重复评测稳定性", "h3")
    doc.block(
        f"每个用例计划执行 {repeat} 次。完整用例 {s['complete']}/{s['task_count']}，"
        f"样本不完整 {s['incomplete']} 个。各个 k 均按完整用例等权统计。"
    )
    doc.block("　·　".join(
        f"{STABILITY[key]} {s[key]}（{pct(s[key + '_rate'])}）" for key in ("all_pass", "mixed", "all_fail")
    ))
    doc.table(
        ["尝试次数 k", "pass@k · 至少一次通过", "pass^k · 每次都通过"],
        [[row["k"], Probability(row["pass_at_k"]), Probability(row["pass_hat_k"])] for row in s["by_k"]],
    )
    doc.block("各用例的通过率、分数和指标只用有效试次。标准差按总体计算，少于两个样本显示 N/A。")
    doc.table(
        ["任务", "有效次数", "通过次数", "通过率", "平均分", "分数标准差", "判定稳定性"],
        [
            [name, f"{case['valid']}/{repeat}", case["passed"], pct(case["pass_rate"]),
             fmt(case["average_reward"]), fmt(case["reward_stddev"]), STABILITY[case["status"]]]
            for name, case in s["tasks"].items()
        ],
    )
    if job["judge_metrics"]:
        doc.block("各用例的自定义指标波动", "h3")
        doc.table(
            ["任务", "指标", "样本数", "均值", "最小值", "最大值", "标准差"],
            [
                [name, key, stats["count"], metric_value(stats["mean"]), metric_value(stats["min"]),
                 metric_value(stats["max"]), metric_value(stats["stddev"])]
                for name, case in s["tasks"].items() for key, stats in case["judge_metrics"].items()
            ],
        )


def describe_job(doc, job, root, output, label):
    doc.block(f"{label}{job['job_id']} · {job['state']}", "h2")
    if job["partial"]:
        doc.block(f"未完成 · 当前快照已归档 {job['terminal']}/{job['planned']} 条。")
    n, valid, passed = job["planned"], job["valid"], job["passed"]
    doc.block(f"通过 {passed} 条，业务失败 {job['failed']} 条，平均分 {fmt(job['average_reward'])}。")
    doc.table(
        ["指标", "计数", "结果"],
        [
            ["总体通过率", f"{passed}/{n}", pct(job["overall_pass_rate"])],
            ["有效通过率", f"{passed}/{valid}", pct(job["valid_pass_rate"])],
            ["有效评估率", f"{valid}/{n}", pct(job["valid_evaluation_rate"])],
            ["完成率", f"{job['terminal']}/{n}", pct(job["completion_rate"])],
        ],
    )
    if "rejudge" in job:
        r = job["rejudge"]
        scope = f"选取 {n}/{r['parent_planned']} 次。" if "parent_planned" in r else ""
        doc.block(
            f"原 Job {job['parent_job_id'] or 'N/A'}。{scope}重评覆盖率 {pct(r['coverage'])}"
            f"（{r['sufficient']}/{n}），证据不足 {r['insufficient']} 条，尚未核实 {r['unknown']} 条。"
        )
    doc.block(f"异常 · {counts(job['exceptions']) or '未记录'}。清理失败 {job['cleanup_failures']} 条。")
    if job["grading_modes"]:
        doc.block("已结束试次的评分方式 · " + counts({GRADING[k]: n for k, n in job["grading_modes"].items()}))
    doc.block(
        f"运行态 {job['runtime_type']} {job['runtime_version']}　·　{job['created_at']}"
    )
    if job["runtime_type"] != "local-python":
        roles = {"judge": "Judge"} if "rejudge" in job else ROLES
        actual = ["、".join(job["actual_models"].get(role, [])) or None for role in roles]
        doc.table(["配置模型", *(f"{name} 实际模型" for name in roles.values())], [[job.get("model"), *actual]])

    metrics = job["judge_metrics"]
    headings = ["任务", "次数", "评分方式", "状态", "分数", "原因"]
    if metrics:
        doc.block("Judge 自定义指标", "h3")
        doc.block("同名指标按有效试次等权汇总。样本数只计实际返回该指标的试次，缺失不补零。")
        doc.table(
            ["指标", "涉及用例数", "样本数", "均值", "最小值", "最大值"],
            [
                [name, s["task_count"], s["count"], metric_value(s["mean"]),
                 metric_value(s["min"]), metric_value(s["max"])]
                for name, s in metrics.items()
            ],
        )
        headings.append("自定义指标")
    if "stability" in job:
        describe_stability(doc, job)
    if metrics or "stability" in job:
        doc.block("试次明细", "h3")
    rows = []
    for trial in job["trials"]:
        terminal = trial["phase"] == "TERMINAL"
        state = (trial["verdict"] or trial["outcome"]) if terminal else trial["phase"]
        link = evidence_link(root, trial["evidence_path"], output)
        row = [
            trial["task_id"], trial["repeat_index"], GRADING.get(trial["grading_mode"]), state.upper(),
            fmt(trial["reward"]) if terminal else None, trial["reason"],
        ]
        if metrics:
            row.append(trial.get("judge_metrics") if terminal and trial["outcome"] == "COMPLETED" else None)
        rows.append(row + [
            fmt(trial["metrics"].get("total_duration_sec")), trial["cleanup_status"],
            trial["reply_count"], trial["stop_reason"], link,
        ])
    doc.table(headings + ["秒", "清理", "补答", "结束原因", "证据"], rows)
    durations = ROLES | {"judge": "评分阶段", "total": "整条任务"}
    resources = [(name, job["durations"][key + "_duration_sec"]) for key, name in durations.items()]
    resources += [("Token · " + k, v) for k, v in job["token_usage"].items()]
    doc.table(
        ["耗时（秒）或 Token", "样本", "均值", "P95", "合计"],
        [[name, v["count"], fmt(v["mean"]), fmt(v["p95"]), fmt(v["sum"])] for name, v in resources],
    )


def describe_comparison(doc, data):
    a, b, pair = data["baseline"], data["candidate"], data["paired"]
    doc.block(f"基线 {a['job_id']} → 对照 {b['job_id']}。差值为对照减基线。")
    if a["partial"] or b["partial"]:
        doc.block("未完成 · 本次对比为部分报告。")
    if "scope_note" in data:
        doc.block(data["scope_note"])
    rows = [["计划数", a["planned"], b["planned"], f"{b['planned'] - a['planned']:+d}"]]
    for key, label in RATES.items():
        rate = key != "average_reward"
        rows.append([
            label, fmt(a[key], percent=rate), fmt(b[key], percent=rate),
            fmt(data["overall_delta"][key], percent=rate, diff=True),
        ])
    for key in sorted(a["exceptions"].keys() | b["exceptions"].keys()):
        x, y = a["exceptions"].get(key, 0), b["exceptions"].get(key, 0)
        rows.append([key, x, y, None if "scope_note" in data else f"{y - x:+d}"])
    doc.table(["各自计划内指标", "基线", "对照", "变化"], rows)
    if "rule_changes" in data:
        r = data["rule_changes"]
        doc.block("同一证据换规则 · 单独统计，不计入严格配对", "h2")
        doc.block(
            f"两侧均有效 {r['count']} 条，缺少有效判定 {r['unscored']} 条。"
            f"平均分变化 {fmt(r['average_reward_delta'], diff=True)}。"
            + counts({k.replace("_to_", "→").upper(): n for k, n in r["transitions"].items()})
        )
    doc.block(f"严格配对 {pair['count']}/{pair['union']} · 覆盖率 {pct(pair['coverage'])}", "h2")
    doc.block(
        f"配对通过率 {pct(pair['baseline_pass_rate'])} → {pct(pair['candidate_pass_rate'])}，"
        f"变化 {fmt(pair['pass_rate_delta'], percent=True, diff=True)}。"
        f"平均分变化 {fmt(pair['average_reward_delta'], diff=True)}。"
    )
    doc.block(counts({k.replace("_to_", "→").upper(): n for k, n in pair["transitions"].items()}))
    if pair["exclusions"]:
        doc.block("排除项 · " + counts({EXCLUSIONS[k]: n for k, n in pair["exclusions"].items()}))
    if "stability" in pair:
        s = pair["stability"]
        doc.block("重复评测稳定性对比", "h3")
        doc.block(f"仅比较全部 {a['repeat']} 次试次均严格配对的用例，共 {s['task_count']} 个。")
        doc.table(
            ["k", "基线 pass@k", "对照 pass@k", "pass@k 变化", "基线 pass^k", "对照 pass^k", "pass^k 变化"],
            [
                [r["k"], pct(r["baseline_pass_at_k"]), pct(r["candidate_pass_at_k"]),
                 fmt(r["pass_at_k_delta"], percent=True, diff=True),
                 pct(r["baseline_pass_hat_k"]), pct(r["candidate_pass_hat_k"]),
                 fmt(r["pass_hat_k_delta"], percent=True, diff=True)]
                for r in s["by_k"]
            ],
        )
    elif a["repeat"] != b["repeat"]:
        doc.block("两侧计划重复次数不同，省略稳定性差值。")
    if pair["judge_metrics"]:
        doc.block("Judge 自定义指标对比", "h3")
        doc.block("在严格配对范围内，每项均值和变化只使用双方都有值的试次。仅一侧有值的试次单独计数。")
        doc.table(
            ["指标", "基线均值", "对照均值", "变化", "可比样本", "仅基线有值", "仅对照有值"],
            [
                [name, metric_value(s["baseline_mean"]), metric_value(s["candidate_mean"]),
                 metric_value(s["mean_delta"], diff=True), s["count"], s["baseline_only"], s["candidate_only"]]
                for name, s in pair["judge_metrics"].items()
            ],
        )
    if pair["judge_metrics"] or "stability" in pair:
        doc.block("配对明细", "h3")
    doc.table(
        ["任务", "次数", "基线", "对照", "分差", "是否纳入"],
        [
            [p["task_id"], p["repeat_index"], p["baseline"], p["candidate"],
             fmt(p["reward_delta"], diff=True), EXCLUSIONS.get(p["excluded_reason"], "纳入")]
            for p in data["pairs"]
        ],
    )


def render(data, root, output, candidate=None):
    doc = Document("评测对比" if candidate else "评测报告")
    if candidate:
        describe_comparison(doc, data)
        describe_job(doc, data["baseline"], root, output, "基线 · ")
        describe_job(doc, data["candidate"], candidate, output, "对照 · ")
    else:
        describe_job(doc, data, root, output, "")
    doc.block("分母为零或数据缺失显示 N/A。仅有效判定计入平均分。耗时分项可能重叠。")
    doc.block(data["isolation_note"])
    return doc.render()

"""Format the same offline tables as Markdown and self-contained HTML."""

import html
import os
from pathlib import Path
from urllib.parse import quote

CSS = Path(__file__).resolve().parents[1] / "assets" / "report.css"
ROLES = {"target": "Target", "user": "模拟用户", "judge": "Judge"}
GRADING = {"script": "脚本", "judge": "Judge Agent"}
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


def evidence_link(root, path, output):
    if not path:
        return None
    try:
        rel = Path(os.path.relpath(root / path, output)).as_posix()
    except ValueError:
        # Across Windows volumes, keep paths local to the candidate Job.
        return f"对照 Job 内的 {path}"
    return ("证据索引", quote(rel, safe="/"))


def cell(value, web):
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
    # Avoid interpreting model output as Markdown images, links or extra table cells.
    return "".join(
        f"&#{ord(c)};" if c in r"\|`*_{}[]()!~#" else c for c in " ".join(escaped.splitlines())
    )


class Document:
    def __init__(self, title):
        self.title = title
        self.md = [f"# {title}"]
        self.web = [f"<h1>{title}</h1>"]

    def block(self, content, tag="p"):
        self.md.append(("## " if tag == "h2" else "") + cell(content, False))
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

    rows = []
    for trial in job["trials"]:
        terminal = trial["phase"] == "TERMINAL"
        state = (trial["verdict"] or trial["outcome"]) if terminal else trial["phase"]
        link = evidence_link(root, trial["evidence_path"], output)
        rows.append([
            trial["task_id"], trial["repeat_index"], GRADING.get(trial["grading_mode"]), state.upper(),
            fmt(trial["reward"]) if terminal else None, trial["reason"],
            fmt(trial["metrics"].get("total_duration_sec")), trial["cleanup_status"],
            trial["reply_count"], trial["stop_reason"], link,
        ])
    doc.table(["任务", "次数", "评分方式", "状态", "分数", "原因", "秒", "清理", "补答", "结束原因", "证据"], rows)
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

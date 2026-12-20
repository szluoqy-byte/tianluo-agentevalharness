"""Offline report views, rendered exclusively from validated values."""

import html
import os
from pathlib import Path
from urllib.parse import quote

CSS = Path(__file__).resolve().parents[1] / "assets" / "report.css"
RATES = {
    "overall_pass_rate": "总体通过率",
    "valid_pass_rate": "有效通过率",
    "valid_evaluation_rate": "有效评估率",
    "completion_rate": "完成率",
    "average_reward": "平均分",
}
DURATION_NAMES = {
    "target_duration_sec": "Target",
    "user_duration_sec": "模拟用户",
    "judge_duration_sec": "Judge",
    "total_duration_sec": "整条任务",
}
EXCLUSIONS = {
    "added": "新增",
    "missing": "缺失",
    "unknown_version": "无法核实版本",
    "input_changed": "任务变化",
    "eval_changed": "评分规则变化",
    "both_changed": "任务与评分规则变化",
    "no_valid_result": "缺少有效评分",
}


def fmt(x, *, percent=False, diff=False):
    if x is None:
        return "N/A"
    sign = "+" if diff and x else ""
    if percent:
        return f"{x * 100:{sign}.1f}" + (" 个百分点" if diff else "%")
    return f"{x:{sign}.4f}".rstrip("0").rstrip(".")


def pct(x):
    return fmt(x, percent=True)


def text(value):
    return "N/A" if value is None else str(value)


def cell(value, web):
    if isinstance(value, tuple):
        title, url = value
        if web:
            return f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>'
        return f"[{title}]({url})"
    escaped = html.escape(text(value))
    if web:
        if escaped == "PASS":
            return '<span class="ok">PASS</span>'
        if escaped in {
            "FAIL",
            "TIMEOUT",
            "EXECUTION_ERROR",
            "PREPARE_ERROR",
            "EVALUATION_ERROR",
            "failed",
        }:
            return f'<span class="bad">{escaped}</span>'
        return escaped
    # Escape punctuation in model text to prevent Markdown images, links or table injection.
    return "".join(
        f"&#{ord(c)};" if c in r"\|`*_{}[]()!~#" else c for c in " ".join(escaped.splitlines())
    )


class Document:
    def __init__(self, title):
        self.title = title
        self.md = [f"# {title}"]
        self.web = [f"<header><small>天罗　/　AgentEvalHarness</small><h1>{title}</h1></header>"]

    def block(self, content, tag="p"):
        self.md.append({"h2": "## ", "h3": "### "}.get(tag, "") + cell(content, False))
        self.web.append(f"<{tag}>{cell(content, True)}</{tag}>")

    def highlights(self, kpis):
        self.md.append(" · ".join(f"**{k}** {v}" for k, v in kpis))
        self.web.append(
            '<div class="kpis">'
            + "".join(f"<div><small>{k}</small><strong>{v}</strong></div>" for k, v in kpis)
            + "</div>"
        )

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

    def render(self, isolation_note):
        self.block("统计与隔离边界", "h2")
        self.block(
            "分母为零或数据缺失显示 N/A。通过率和平均分只按已归档的终态计分，"
            "总体通过率仍以计划数为分母。跨任务均分仅供汇总，各评分标准可能不同。"
        )
        self.block(isolation_note)
        page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{self.title} · 天罗</title>
<style>{CSS.read_text(encoding="utf-8-sig")}</style></head>
<body><main>{"".join(self.web)}</main></body></html>"""
        return "\n\n".join(self.md) + "\n", page + "\n"


def identity(job):
    name = job["job_id"]
    return f"{name}（配置模型 {job['model']}）" if job.get("model") else name


def evidence_link(root, path, output):
    if not path:
        return None
    try:
        rel = Path(os.path.relpath(root / path, output)).as_posix()
    except ValueError:
        # A relative URL cannot span Windows drives or unrelated UNC shares.
        # Keep the index locatable without disclosing an absolute path in a shared report.
        return f"对照 Job 内的 {path}"
    return ("证据索引", quote(rel, safe="/"))


def describe_job(doc, job, root, output, label):
    if label:
        doc.block(label, "h2")
    runtime = job["runtime_type"]
    if job["runtime_version"]:
        runtime += f" {job['runtime_version']}"
    doc.block(
        f"{job['job_id']}　·　运行态 {runtime}　·　适配器版本 {job['adapter_version']}　·　"
        f"{job['created_at']}　·　{job['state']}"
    )
    if job["partial"]:
        doc.block(f"未完成 · 这是部分报告，还有 {job['planned'] - job['terminal']} 条尚未归档。")
    roles = {"target": "Target", "user": "模拟用户", "judge": "Judge"}
    if job["mode"] == "rejudge":
        roles = {"judge": "Judge"}
    actual = ["、".join(job["actual_models"].get(role, [])) or None for role in roles]
    doc.table(
        ["配置模型", *(f"{name} 实际模型" for name in roles.values())],
        [[job.get("model"), *actual]],
    )
    doc.highlights(
        [
            ("总体通过率", pct(job["overall_pass_rate"])),
            ("通过", job["passed"]),
            ("业务失败", job["failed"]),
            ("平均分", fmt(job["average_reward"])),
        ]
    )
    n, valid = job["planned"], job["valid"]
    doc.table(
        ["指标", "计数", "结果"],
        [
            [RATES[key], f"{num}/{den}", pct(job[key])]
            for key, num, den in (
                ("overall_pass_rate", job["passed"], n),
                ("valid_pass_rate", job["passed"], valid),
                ("valid_evaluation_rate", valid, n),
                ("completion_rate", job["terminal"], n),
            )
        ],
    )
    if "rejudge" in job:
        r = job["rejudge"]
        doc.block("历史重评", "h3")
        doc.block(
            f"原 Job {job['parent_job_id'] or 'N/A'}。重评覆盖率 {pct(r['coverage'])}"
            f"（{r['sufficient']}/{n}），证据不足 {r['insufficient']} 条，尚未核实 {r['unknown']} 条。"
        )
    doc.block("异常与清理", "h3")
    doc.block(
        "　·　".join(f"{name} {num}" for name, num in sorted(job["exceptions"].items()))
        or "未记录异常。"
    )
    doc.block(f"清理失败 {job['cleanup_failures']} 条，已提交的业务判定保持不变。")
    doc.block("资源消耗", "h3")
    resources = [(DURATION_NAMES[k], v) for k, v in job["durations"].items()]
    resources += [("Token · " + k, v) for k, v in job["token_usage"].items()]
    doc.table(
        ["耗时（秒）或 Token", "样本", "均值", "P95", "合计"],
        [
            [name, value["count"], fmt(value["mean"]), fmt(value["p95"]), fmt(value["sum"])]
            for name, value in resources
        ],
    )
    doc.block("耗时分项可能重叠，整条任务按实际墙钟时间计算。未采集的指标不补零。")
    doc.block("任务明细", "h3")
    rows = []
    for row in job["trials"]:
        state = (row["verdict"] or row["outcome"]) if row["phase"] == "TERMINAL" else row["phase"]
        link = evidence_link(root, row["evidence_path"], output)
        rows.append(
            [
                row["task_id"],
                row["repeat_index"],
                state.upper(),
                fmt(row["reward"]),
                row["reason"],
                fmt(row["metrics"].get("total_duration_sec")),
                row["cleanup_status"],
                row["reply_count"],
                row["stop_reason"],
                link,
            ]
        )
    doc.table(
        ["任务", "次数", "状态", "分数", "原因", "秒", "清理", "补答", "结束原因", "证据"], rows
    )


def describe_comparison(doc, data):
    a, b, pair = data["baseline"], data["candidate"], data["paired"]
    doc.block(f"基线 {identity(a)}　→　对照 {identity(b)}。差值为对照减基线。")
    if a["partial"] or b["partial"]:
        doc.block("未完成 · 至少一组任务尚未全部归档，本次对比为部分报告。")
    doc.highlights(
        [
            (
                "总体通过率变化",
                fmt(data["overall_delta"]["overall_pass_rate"], percent=True, diff=True),
            ),
            ("配对通过率变化", fmt(pair["pass_rate_delta"], percent=True, diff=True)),
            ("配对覆盖", f"{pair['count']}/{pair['union']}"),
        ]
    )
    doc.block("全量结果", "h2")
    table = [["计划数", a["planned"], b["planned"], f"{b['planned'] - a['planned']:+d}"]]
    for key, label in RATES.items():
        rate = key != "average_reward"
        table.append(
            [
                label,
                fmt(a[key], percent=rate),
                fmt(b[key], percent=rate),
                fmt(data["overall_delta"][key], percent=rate, diff=True),
            ]
        )
    for key in sorted(a["exceptions"].keys() | b["exceptions"].keys()):
        x, y = a["exceptions"].get(key, 0), b["exceptions"].get(key, 0)
        table.append([key, x, y, f"{y - x:+d}"])
    doc.table(["指标", "基线", "对照", "变化"], table)
    doc.block("严格配对与覆盖", "h2")
    doc.block(
        f"按任务和重复序号对齐，共 {pair['union']} 项，"
        f"其中 {pair['count']} 对的版本一致且两边均有有效评分。覆盖率 {pct(pair['coverage'])}。"
    )
    doc.block(
        f"配对通过率 {pct(pair['baseline_pass_rate'])} → {pct(pair['candidate_pass_rate'])}。"
        f"平均分变化 {fmt(pair['average_reward_delta'], diff=True)}。"
    )
    doc.block(
        "　·　".join(
            f"{name.replace('_to_', '→').upper()} {count}"
            for name, count in pair["transitions"].items()
        )
    )
    if pair["exclusions"]:
        doc.block("　·　".join(f"{EXCLUSIONS[k]} {n}" for k, n in pair["exclusions"].items()))
        doc.block("配对差异仅反映可比部分。排除项和技术异常未计为业务回归。")
    doc.table(
        ["任务", "次数", "基线", "对照", "分差", "是否纳入"],
        [
            [
                p["task_id"],
                p["repeat_index"],
                p["baseline"],
                p["candidate"],
                fmt(p["reward_delta"], diff=True),
                EXCLUSIONS.get(p["excluded_reason"], "纳入"),
            ]
            for p in data["pairs"]
        ],
    )


def render(data, root, output, candidate=None):
    doc = Document("评测对比" if candidate else "评测报告")
    if candidate:
        describe_comparison(doc, data)
        describe_job(doc, data["baseline"], root, output, "基线明细")
        describe_job(doc, data["candidate"], candidate, output, "对照明细")
    else:
        describe_job(doc, data, root, output, "")
    return doc.render(data["isolation_note"])

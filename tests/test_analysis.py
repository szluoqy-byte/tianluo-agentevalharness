"""FR-ANA-01..03: independent offline contract tests using only standard result files."""

import importlib.util
import json
import ntpath
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from unittest.mock import patch
from urllib.parse import quote

SKILL = Path(__file__).resolve().parents[1] / "skills" / "tianluo-eval-analysis"
STAMP = "2026-12-19T09:00:00+08:00"


def write(path, **fields):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def update(path, **fields):
    write(path, **(read(path) | fields))


def folder(job, task="ticket", repeat=1):
    return job / "trials" / task / f"trial-{repeat:03d}"


def set_models(trial, actual_models):
    path = trial / "result.json"
    update(path, metrics=read(path)["metrics"] | {"actual_models": actual_models})


def link_directory(link, target):
    if os.name == "nt":
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            check=True, capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        copy = self.home / "独立副本" / SKILL.name
        shutil.copytree(SKILL, copy, ignore=shutil.ignore_patterns("__pycache__"))
        self.entry = copy / "scripts" / "analyze.py"

    def invoke(self, old, new=None, *, error=None, stdout=False, details=False):
        cmd = [sys.executable, "-I", "-S", "-B", self.entry, "--job", old]
        if new:
            cmd += ["--compare", new]
        if details:
            cmd.append("--details")
        elif not stdout:
            cmd.append("--report")
        result = subprocess.run(
            cmd,
            cwd=self.home,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=15,
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        if stdout or details:
            return json.loads(result.stdout)
        paths = {k: Path(path) for k, path in json.loads(result.stdout).items()}
        self.assertTrue(paths["report_dir"].is_relative_to(old / "reports"))
        for name in ("summary", "markdown", "html"):
            self.assertTrue(paths[name].is_file())
        return read(paths["summary"]), paths

    def make_job(self, name, outcomes, mode="full", tasks=("ticket",)):
        job = self.home / name
        plan = [
            {
                "task_id": task,
                "input_hash": "i",
                "eval_hash": "e",
            }
            for task in tasks
        ]
        write(
            job / "manifest.json",
            job_id=name,
            created_at=STAMP,
            tasks=plan,
            runtime_type="test",
            runtime_version="1.2",
            model=None,
            mode=mode,
            repeat=len(outcomes),
        )
        n = len(tasks) * len(outcomes)
        write(
            job / "status.json",
            job_id=name,
            updated_at=STAMP,
            state="FINISHED",
            phase_counts={},
            planned=n,
            terminal=n,
        )
        for task in tasks:
            for repeat, code in enumerate(outcomes, 1):
                trial = folder(job, task, repeat)
                scored = code in {"pass", "fail"}
                evidence = trial / "target" / "evidence.json"
                write(evidence, session_id="one")
                write(
                    trial / "result.json",
                    job_id=name,
                    task_id=task,
                    trial_id=trial.name,
                    repeat_index=repeat,
                    phase="TERMINAL",
                    outcome="COMPLETED" if scored else code,
                    verdict=code if scored else None,
                    reward={"pass": 0.7, "fail": 0.1}.get(code),
                    cleanup_status="skipped",
                    error=None if scored else {"message": "error"},
                    evidence_path=evidence.relative_to(job).as_posix(),
                    updated_at=STAMP,
                    reply_count=2,
                    stop_reason="ended",
                    evidence_status="sufficient"
                    if scored
                    else ("insufficient" if code == "INSUFFICIENT_EVIDENCE" else "unknown"),
                    reason="核对工单" if scored else ("缺证" if code == "INSUFFICIENT_EVIDENCE" else None),
                    metrics={
                        "target_duration_sec": repeat,
                        "user_duration_sec": 0.1,
                        "total_duration_sec": repeat + 1,
                        "token_usage": {"target": {"input": repeat}, "user": {"output": 0}},
                        "actual_models": {},
                    },
                )
        return job

    def test_stdout_without_writes_or_private_runtime_config(self):
        old = self.make_job("old", ["pass"])
        new = self.make_job("new", ["fail"])
        write(old / "status.json", job_id="old", state="FINISHED", planned=1, terminal=1)
        update(folder(old) / "result.json", metrics={"total_duration_sec": 2, "token_usage": {}, "actual_models": {}})
        single = self.invoke(old, stdout=True)
        comparison = self.invoke(old, new, stdout=True)
        self.assertFalse((old / "reports").exists())
        self.assertFalse((new / "reports").exists())
        self.assertEqual(single, comparison["baseline"])
        self.assertEqual(single["durations"]["target_duration_sec"]["count"], 0)
        self.assertNotIn("trials", single)
        self.assertNotIn("tasks", single)
        self.assertNotIn("stability", single)
        self.assertNotIn("stability", comparison["paired"])
        self.assertNotIn("pairs", comparison)
        self.assertEqual(comparison["examples"][0]["transition"], "pass_to_fail")
        self.assertEqual(comparison["candidate"]["examples"]["FAIL"]["task_id"], "ticket")
        full = self.invoke(old, new, details=True)
        self.assertFalse((old / "reports").exists())
        report, files = self.invoke(old, new)
        self.assertEqual(full, report)
        self.assertNotIn("重复评测稳定性", files["html"].read_text(encoding="utf-8"))

    def test_repeat_stability_uses_all_subsets_and_verdict_not_reward(self):
        job = self.make_job("mixed", ["fail", "fail", "pass", "pass"])
        for i in (1, 2, 3, 4):
            metrics = {1: {"长度": 60, "x": 0}, 3: {"长度": 66}}.get(i, {})
            update(folder(job, repeat=i) / "result.json", reward=1 if i <= 2 else 0, judge_metrics=metrics)
        data, files = self.invoke(job)
        self.assertEqual(data, self.invoke(job, details=True))
        stats = data["stability"]
        summary = self.invoke(job, stdout=True)["stability"]
        self.assertEqual(summary, {k: v for k, v in stats.items() if k != "tasks"})
        self.assertEqual(stats["by_k"], [
            {"k": 1, "pass_at_k": 0.5, "pass_hat_k": 0.5},
            {"k": 2, "pass_at_k": 5 / 6, "pass_hat_k": 1 / 6},
            {"k": 3, "pass_at_k": 1, "pass_hat_k": 0},
            {"k": 4, "pass_at_k": 1, "pass_hat_k": 0},
        ])
        self.assertEqual(stats["mixed_rate"], 1)
        case = stats["tasks"]["ticket"]
        self.assertEqual(case["status"], "mixed")
        self.assertEqual((case["valid"], case["passed"], case["pass_rate"]), (4, 2, 0.5))
        self.assertEqual((case["average_reward"], case["reward_stddev"]), (0.5, 0.5))
        self.assertEqual(case["judge_metrics"]["长度"], {
            "count": 2, "mean": 63, "min": 60, "max": 66, "stddev": 3,
        })
        self.assertIsNone(case["judge_metrics"]["x"]["stddev"])
        for kind in ("markdown", "html"):
            text = files[kind].read_text(encoding="utf-8")
            for term in ("pass@k", "pass^k", "83.3%", "16.7%", "判定波动", "各用例的自定义指标波动"):
                self.assertIn(term, text)

    def test_stability_keeps_a_constant_cohort_and_exposes_incomplete_tasks(self):
        job = self.make_job("partial", ["pass", "pass"], tasks=("a", "b", "c", "d"))
        for i in (1, 2):
            update(folder(job, "b", i) / "result.json", verdict="fail")
        update(folder(job, "c", 2) / "result.json", phase="CLEANING")
        shutil.rmtree(folder(job, "d"))
        update(folder(job, "d", 2) / "result.json", outcome="TIMEOUT", verdict=None, reward=None)
        update(job / "status.json", state="RUNNING", terminal=6)
        data, _ = self.invoke(job)
        self.assertEqual(data["valid_pass_rate"], 3 / 5)
        s = data["stability"]
        self.assertEqual((s["task_count"], s["complete"], s["incomplete"]), (4, 2, 2))
        self.assertEqual((s["all_pass_rate"], s["all_fail_rate"], s["mixed_rate"]), (0.5, 0.5, 0))
        for row in s["by_k"]:
            self.assertEqual((row["pass_at_k"], row["pass_hat_k"]), (0.5, 0.5))
        self.assertEqual(s["tasks"]["c"]["status"], "incomplete")
        self.assertEqual(s["tasks"]["c"]["pass_rate"], 1)
        self.assertIsNone(s["tasks"]["c"]["reward_stddev"])
        self.assertIsNone(s["tasks"]["d"]["pass_rate"])
        self.assertIsNone(s["tasks"]["d"]["average_reward"])

    def test_comparison_stability_requires_every_repeat_to_be_strictly_paired(self):
        tasks = ("a", "b", "changed", "missing")
        old = self.make_job("old", ["pass"] * 4, tasks=tasks)
        new = self.make_job("new", ["fail", "pass", "fail", "pass"], tasks=tasks)
        for i in range(1, 5):
            update(folder(old, "b", i) / "result.json", verdict="fail")
        plan = read(new / "manifest.json")["tasks"]
        plan[2]["eval_hash"] = "other"
        update(new / "manifest.json", tasks=plan)
        update(folder(new, "missing", 4) / "result.json", outcome="CANCELLED", reward=None, verdict=None)
        data, files = self.invoke(old, new)
        self.assertEqual(data["paired"]["count"], 11)
        s = data["paired"]["stability"]
        self.assertEqual(s["task_count"], 2)
        self.assertEqual(s["by_k"][0]["pass_at_k_delta"], 0)
        self.assertEqual(s["by_k"][-1], {
            "k": 4, "baseline_pass_at_k": 0.5, "candidate_pass_at_k": 1, "pass_at_k_delta": 0.5,
            "baseline_pass_hat_k": 0.5, "candidate_pass_hat_k": 0, "pass_hat_k_delta": -0.5,
        })
        self.assertEqual(self.invoke(old, new, stdout=True)["paired"]["stability"], s)
        for kind in ("markdown", "html"):
            text = files[kind].read_text(encoding="utf-8")
            for term in ("重复评测稳定性对比", "+50.0 个百分点", "-50.0 个百分点"):
                self.assertIn(term, text)
        short = self.make_job("short", ["pass"] * 2, tasks=tasks)
        comparison, files = self.invoke(old, short)
        self.assertNotIn("stability", comparison["paired"])
        self.assertIn("重复次数不同", files["markdown"].read_text(encoding="utf-8"))

    def test_single_job_and_reanalysis(self):
        job = self.make_job("初始任务", ["pass", "fail", "TIMEOUT", "CANCELLED", "PREPARE_ERROR"])
        update(folder(job) / "result.json", cleanup_status="failed")
        data, paths = self.invoke(job)
        self.assertTrue(paths["report_dir"].name.startswith("job-"))
        self.assertEqual(data["overall_pass_rate"], 0.2)
        self.assertEqual(data["valid_pass_rate"], 0.5)
        self.assertEqual(data["valid_evaluation_rate"], 0.4)
        self.assertEqual(data["completion_rate"], 1)
        self.assertAlmostEqual(data["average_reward"], 0.4)
        self.assertEqual(data["cleanup_failures"], 1)
        self.assertEqual(data["failed"], 1)
        self.assertEqual(data["judge_metrics"], {})
        self.assertEqual(data["token_usage"]["target.input"]["sum"], 15)
        self.assertEqual(data["token_usage"]["user.output"]["sum"], 0)
        self.assertIsNone(data["durations"]["judge_duration_sec"]["mean"])
        self.assertEqual(data["trials"][0]["reason"], "核对工单")
        self.assertIn("Memory", data["isolation_note"])
        original = {k: p.read_bytes() for k, p in paths.items() if p.is_file()}
        again, next_paths = self.invoke(job)
        self.assertEqual(again, data)
        self.assertNotEqual(next_paths["report_dir"], paths["report_dir"])
        for key, value in original.items():
            self.assertEqual(paths[key].read_bytes(), value)
        for filename in ("markdown", "html"):
            self.assertNotIn("自定义指标", next_paths[filename].read_text(encoding="utf-8"))
            self.assertIn(
                "../../trials/ticket/trial-001/target/evidence.json",
                next_paths[filename].read_text(encoding="utf-8"),
            )

    def test_sparse_judge_metrics_count_distinct_tasks_and_weight_each_scored_trial(self):
        job = self.make_job("mixed", ["pass", "fail", "TIMEOUT"], tasks=("sms", "ticket", "total"))
        first = {"format_correct": 1, "字数": 60, "误差": -0.25, "精度": 1e-7}
        update(folder(job, "sms") / "result.json", judge_metrics=first)
        update(folder(job, "sms", 2) / "result.json", judge_metrics={"format_correct": 0, "字数": 63})
        update(folder(job, "ticket") / "result.json", judge_metrics={"format_correct": 1, "Format_correct": 0})
        update(folder(job, "ticket", 2) / "result.json", judge_metrics={})
        update(folder(job, "total") / "result.json", judge_metrics={"decimal_only": 1})
        data, files = self.invoke(job)
        self.assertEqual(self.invoke(job, details=True), data)
        stats = data["judge_metrics"]
        self.assertEqual(self.invoke(job, stdout=True)["judge_metrics"], stats)
        self.assertEqual(stats["format_correct"], {
            "task_count": 2, "count": 3, "mean": 2 / 3, "min": 0, "max": 1,
        })
        self.assertEqual(stats["字数"], {
            "task_count": 1, "count": 2, "mean": 61.5, "min": 60, "max": 63,
        })
        self.assertEqual(stats["Format_correct"]["mean"], 0)
        self.assertEqual(stats["误差"]["mean"], -0.25)
        self.assertEqual(stats["decimal_only"]["count"], 1)
        self.assertEqual(data["trials"][0]["judge_metrics"], first)
        self.assertEqual(data["trials"][4]["judge_metrics"], {})
        self.assertNotIn("judge_metrics", data["trials"][7])
        self.assertAlmostEqual(data["average_reward"], 0.4)
        for name in ("html", "markdown"):
            text = files[name].read_text(encoding="utf-8")
            self.assertIn("Judge 自定义指标", text)
            self.assertIn("format_correct=0", text)
            self.assertIn("字数=63", text)
            self.assertIn("精度=1e-07", text)
            self.assertIn("61.5", text)
        self.assertIn("<details><summary>4 项指标</summary>", files["html"].read_text(encoding="utf-8"))

    def test_judge_metric_comparison_uses_only_joint_observations_within_strict_pairs(self):
        old = self.make_job("old", ["pass", "fail", "TIMEOUT"])
        new = self.make_job("new", ["pass", "pass", "pass"])
        update(folder(old) / "result.json", judge_metrics={"时间": 1, "字数": 60, "旧": 0})
        update(folder(new) / "result.json", judge_metrics={"时间": 1, "字数": 63, "新": 1})
        update(folder(old, repeat=2) / "result.json", judge_metrics={"时间": 0, "字数": 63})
        update(folder(new, repeat=2) / "result.json", judge_metrics={"字数": 61})
        update(folder(new, repeat=3) / "result.json", judge_metrics={"不配对": 1})
        data, files = self.invoke(old, new)
        paired = data["paired"]["judge_metrics"]
        self.assertEqual(self.invoke(old, new, stdout=True)["paired"]["judge_metrics"], paired)
        self.assertEqual(data["baseline"]["judge_metrics"]["时间"]["mean"], 0.5)
        self.assertEqual(data["candidate"]["judge_metrics"]["时间"]["mean"], 1)
        self.assertEqual(paired["时间"], {
            "count": 1, "baseline_only": 1, "candidate_only": 0,
            "baseline_mean": 1, "candidate_mean": 1, "mean_delta": 0,
        })
        self.assertEqual(paired["字数"], {
            "count": 2, "baseline_only": 0, "candidate_only": 0,
            "baseline_mean": 61.5, "candidate_mean": 62, "mean_delta": 0.5,
        })
        self.assertEqual(paired["旧"], {
            "count": 0, "baseline_only": 1, "candidate_only": 0,
            "baseline_mean": None, "candidate_mean": None, "mean_delta": None,
        })
        self.assertEqual(paired["新"]["candidate_only"], 1)
        self.assertNotIn("不配对", paired)
        self.assertIn("不配对", data["candidate"]["judge_metrics"])
        for name in ("html", "markdown"):
            text = files[name].read_text(encoding="utf-8")
            self.assertIn("Judge 自定义指标对比", text)
            self.assertIn("仅基线有值", text)
            self.assertIn("+0.5", text)
        self.assertIn("| 旧 | N/A | N/A | N/A | 0 | 1 | 0 |", files["markdown"].read_text(encoding="utf-8"))

    def test_judge_metrics_reject_invalid_archives_before_publication(self):
        job = self.make_job("invalid", ["pass"])
        path = folder(job) / "result.json"
        for metrics in (None, [], True, {" ": 1}, {"x": True}, {"x": "1"}, {"x": None},
                        {"x": []}, {"x": {"value": 1}}):
            with self.subTest(metrics=metrics):
                update(path, judge_metrics=metrics)
                self.invoke(job, error="judge_metrics")
        raw = json.dumps(read(path) | {"judge_metrics": {"x": 444}})
        path.write_text(raw.replace("444", "1e999"), encoding="utf-8")
        self.invoke(job, error="judge_metrics")
        path.write_text(raw.replace("444", '1, "x": 0'), encoding="utf-8")
        self.invoke(job, error="重复的 JSON 字段")
        self.assertFalse((job / "reports").exists())

    def test_large_judge_numbers_survive_summary_and_comparison(self):
        old = self.make_job("old", ["pass", "pass"])
        new = self.make_job("new", ["fail", "fail"])
        for i in (1, 2):
            update(folder(old, repeat=i) / "result.json", judge_metrics={"big": 10**400, "scaled": 1e308})
            update(folder(new, repeat=i) / "result.json", judge_metrics={"big": 10**400 + i * 2})
        data, _ = self.invoke(old, new)
        self.assertEqual(data["baseline"]["judge_metrics"]["scaled"]["mean"], 1e308)
        self.assertEqual(data["paired"]["judge_metrics"]["big"]["mean_delta"], 3)

    def test_windows_paths_bom_and_redirected_console(self):
        task = "归档 #1"
        job = self.make_job("中文 空格", ["pass"], tasks=(task,))
        result = folder(job, task) / "result.json"
        link = read(result)["evidence_path"]
        for item in job.rglob("*.json"):
            obj = json.dumps(read(item), ensure_ascii=False, indent=2)
            encoding = "utf-8-sig"
            item.write_text(obj, encoding=encoding, newline="\r\n")
        with patch.dict(os.environ, PYTHONIOENCODING="cp936"):
            data, paths = self.invoke(job)
        self.assertEqual(data["trials"][0]["evidence_path"], link)
        self.assertEqual(data["trials"][0]["reason"], "核对工单")
        for key in ("html", "markdown"):
            document = paths[key].read_text(encoding="utf-8")
            self.assertIn("../../" + quote(link), document)
            self.assertNotIn(str(job), document)
        update(result, evidence_path=r"..\outside.json")
        self.invoke(job, error="evidence_path")

    def test_compare_across_drives_avoids_absolute_links(self):
        spec = importlib.util.spec_from_file_location("report", SKILL / "scripts/report.py")
        report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(report)
        relative = "trials/任务 #1/trial-001/target/evidence.json"
        with patch.object(report.os.path, "relpath", ntpath.relpath):
            for candidate in (r"E:\存档", r"\\server\share\jobs"):
                title = report.evidence_link(
                    PureWindowsPath(candidate), relative, PureWindowsPath(r"F:\base\reports")
                )
                self.assertIn(relative, title)
                self.assertNotIn(candidate, title)

    def test_nonportable_names_rejected_before_report(self):
        job = self.make_job("job", ["pass"])
        task = read(job / "manifest.json")["tasks"][0]
        for name in ("CON.txt", "LPT²", "C:escape", "ticket.", "ticket ", "a|b", "x\\y"):
            with self.subTest(name=name):
                update(job / "manifest.json", tasks=[dict(task, task_id=name)])
                self.invoke(job, error="task_id")
        update(job / "manifest.json", tasks=[task, dict(task, task_id="TICKET")])
        update(job / "status.json", planned=2)
        self.invoke(job, error="task_id")
        self.assertFalse((job / "reports").exists())

    def test_rejudge_keeps_denominator_and_unknown(self):
        job = self.make_job("重评", ["pass"] * 8 + ["INSUFFICIENT_EVIDENCE"] * 2, "rejudge")
        set_models(folder(job), {
            "judge": ["judge-model"], "target": ["old-target"]
        })
        data, files = self.invoke(job)
        self.assertEqual(data["actual_models"], {"judge": ["judge-model"]})
        self.assertNotIn("Target 实际模型", files["markdown"].read_text(encoding="utf-8"))
        self.assertEqual(data["valid_pass_rate"], 1)
        self.assertEqual(data["overall_pass_rate"], 0.8)
        self.assertEqual(data["failed"], 0)
        self.assertEqual(
            data["rejudge"], {"coverage": 0.8, "sufficient": 8, "insufficient": 2, "unknown": 0}
        )
        update(folder(job) / "result.json", verdict=None, reward=None, outcome="EVALUATION_ERROR")
        more, _ = self.invoke(job)
        self.assertEqual(more["rejudge"]["coverage"], 0.8)
        self.assertEqual(more["valid_evaluation_rate"], 0.7)

    def test_compare_timeouts_separate_from_regressions(self):
        old = self.make_job("old", ["pass"] * 10)
        new = self.make_job("new", ["pass"] * 5 + ["TIMEOUT"] * 5)
        data, files = self.invoke(old, new)
        self.assertEqual(data["overall_delta"]["overall_pass_rate"], -0.5)
        self.assertEqual(data["paired"]["coverage"], 0.5)
        self.assertEqual(data["paired"]["pass_rate_delta"], 0)
        self.assertEqual(data["paired"]["transitions"]["pass_to_fail"], 0)
        self.assertEqual(data["paired"]["exclusions"], {"no_valid_result": 5})
        self.assertFalse((new / "reports").exists())
        for key in ("markdown", "html"):
            rendered = files[key].read_text(encoding="utf-8")
            self.assertIn("-50.0 个百分点", rendered)
            self.assertIn("5/10", rendered)
            self.assertIn("TIMEOUT", rendered)

    def test_scoped_rejudge_separates_rule_effects_and_keeps_both_denominators(self):
        old = self.make_job("old", ["pass", "pass"], tasks=("a", "b"))
        new = self.make_job("new", ["fail", "EVALUATION_ERROR"], "rejudge", tasks=("b",))
        update(folder(old, "b") / "result.json", judge_metrics={"quality": 1})
        update(folder(new, "b") / "result.json", judge_metrics={"quality": 0})
        tasks = read(new / "manifest.json")["tasks"]
        tasks[0]["eval_hash"] = "new-rules"
        update(new / "manifest.json", tasks=tasks, parent_job_id="old", parent_planned=4)
        data, files = self.invoke(old, new)
        summary = self.invoke(old, new, stdout=True)
        self.assertEqual(data["rule_changes"], summary["rule_changes"])
        self.assertEqual(data["rule_changes"]["transitions"], {"pass_to_fail": 1})
        self.assertAlmostEqual(data["rule_changes"]["average_reward_delta"], -0.6)
        self.assertEqual(data["rule_changes"]["unscored"], 1)
        self.assertEqual(data["paired"]["count"], 0)
        self.assertEqual(data["paired"]["judge_metrics"], {})
        self.assertEqual(data["baseline"]["judge_metrics"]["quality"]["mean"], 1)
        self.assertEqual(data["candidate"]["judge_metrics"]["quality"]["mean"], 0)
        self.assertEqual(data["paired"]["exclusions"], {"not_selected": 2, "eval_changed": 2})
        self.assertTrue(all(v is None for v in data["overall_delta"].values()))
        scope = summary["candidate"]["rejudge"]
        self.assertEqual((scope["selected"], scope["parent_planned"], scope["coverage"]), (2, 4, .5))
        for key in ("markdown", "html"):
            rendered = files[key].read_text(encoding="utf-8")
            for phrase in ("选取 2/4 次", "同一证据换规则", "未选入本次重评", "省略总体差值"):
                self.assertIn(phrase, rendered)
        reverse = self.invoke(new, old, stdout=True)
        self.assertEqual(reverse["rule_changes"]["transitions"], {"fail_to_pass": 1})
        update(new / "manifest.json", parent_job_id="unrelated")
        self.assertNotIn("rule_changes", self.invoke(old, new, stdout=True))
        update(new / "manifest.json", parent_planned=1)
        self.invoke(new, error="parent_planned")

    def test_exclusions_precedence_and_empty_pairs(self):
        old = self.make_job("a", ["pass"], tasks=("same", "removed", "input", "judge", "unknown"))
        new = self.make_job("b", ["fail"], tasks=("same", "added", "input", "judge", "unknown"))
        tasks = read(new / "manifest.json")["tasks"]
        tasks[2]["input_hash"] = "changed"
        tasks[3]["eval_hash"] = "changed"
        tasks[4]["eval_hash"] = ""
        update(new / "manifest.json", tasks=tasks)
        data, _ = self.invoke(old, new)
        self.assertEqual(data["paired"]["transitions"]["pass_to_fail"], 1)
        self.assertEqual(data["paired"]["union"], 6)
        self.assertAlmostEqual(data["paired"]["average_reward_delta"], -0.6)
        self.assertEqual(
            data["paired"]["exclusions"],
            {"added": 1, "missing": 1, "input_changed": 1, "eval_changed": 1, "unknown_version": 1},
        )
        tasks[0]["input_hash"] = "changed"
        update(new / "manifest.json", tasks=tasks)
        data, _ = self.invoke(old, new)
        self.assertIsNone(data["paired"]["pass_rate_delta"])
        self.assertIsNone(data["paired"]["average_reward_delta"])

    def test_running_job_cannot_claim_the_final_report(self):
        job = self.make_job("pending", ["pass"])
        update(job / "status.json", state="RUNNING", terminal=0)
        data, files = self.invoke(job)
        self.assertTrue(data["partial"])
        self.assertTrue(files["report_dir"].name.startswith("partial-"))
        update(job / "status.json", state="FINISHED", terminal=1)
        self.assertTrue(self.invoke(job)[1]["report_dir"].name.startswith("job-"))

    def test_blocked_during_cleanup_is_not_scored(self):
        job = self.make_job("blocked", ["pass"])
        update(job / "status.json", state="RECOVERY_REQUIRED", terminal=0)
        update(folder(job) / "result.json", phase="CLEANING", recovery_reason="清理暂停", judge_metrics={"x": 1})
        data, files = self.invoke(job)
        self.assertEqual(data["valid"], 0)
        self.assertEqual(data["judge_metrics"], {})
        self.assertEqual(data["trials"][0]["reason"], "清理暂停")
        self.assertIn("CLEANING | N/A | 清理暂停", files["markdown"].read_text(encoding="utf-8"))

    def test_partial_zero_and_nearest_rank(self):
        job = self.make_job("unfinished", ["TIMEOUT"] * 21)
        shutil.rmtree(folder(job, repeat=4))
        update(job / "status.json", state="RUNNING", terminal=18)
        data, files = self.invoke(job)
        self.assertTrue(data["partial"])
        self.assertEqual(data["terminal"], 20)
        self.assertEqual(data["durations"]["target_duration_sec"]["p95"], 20)
        self.assertIsNone(data["average_reward"])
        self.assertIsNone(data["valid_pass_rate"])
        self.assertIn("未完成", files["html"].read_text(encoding="utf-8"))
        self.assertTrue(files["report_dir"].name.startswith("partial-"))
        self.assertFalse((job / "reports" / "summary.json").exists())

    def test_hostile_text_and_local_links(self):
        job = self.make_job("test", ["pass"], tasks=("x #1",))
        result = folder(job, "x #1") / "result.json"
        update(result, reason='<img src=x onerror="alert(1)">\n![exfil](https://example.com) |')
        update(result, judge_metrics={'<script>![metric](url)\n|': 42})
        data, paths = self.invoke(job)
        self.assertIn("onerror", data["trials"][0]["reason"])
        for key in ("html", "markdown"):
            source = paths[key].read_text(encoding="utf-8")
            self.assertIn("x%20%231", source)
            self.assertNotIn("<img", source)
            self.assertNotIn("<script>", source)
            self.assertIn("&lt;script&gt;", source)
            if key == "markdown":
                self.assertNotIn("![exfil]", source)
                self.assertNotIn("![metric]", source)
                self.assertIn("&#124;=42", source)
        update(result, evidence_path="../../other/file.html")
        self.invoke(job, error="evidence_path")

    def test_report_identifies_configured_model_and_omits_provider_secrets(self):
        one = self.make_job("model-one", ["pass"])
        two = self.make_job("model-two", ["pass"])
        update(
            one / "manifest.json", model="test/test-model", instance_id="private-key"
        )
        update(two / "manifest.json", model="<script>unsafe</script>")
        for candidate in (None, two):
            _, files = self.invoke(one, candidate)
            for key in ("summary", "markdown", "html"):
                source = files[key].read_text(encoding="utf-8")
                self.assertIn("test/test-model", source)
                self.assertNotIn("private-key", source)
                if candidate and key != "summary":
                    self.assertNotIn("<script>", source)
                    self.assertIn("&lt;script&gt;", source)

    def test_runtime_and_actual_models_by_role(self):
        job = self.make_job("runtime", ["pass", "TIMEOUT"])
        update(job / "manifest.json", runtime_version="2.3", model="alias")
        first = {"target": ["a", "b"], "user": [], "judge": ["<img>![x](url)"]}
        set_models(folder(job), first)
        set_models(folder(job, repeat=2), {"target": ["b", "c"]})
        candidate = self.make_job("candidate", ["pass"])
        update(candidate / "manifest.json", model="configured-only")
        data, files = self.invoke(job, candidate)
        baseline = data["baseline"]
        self.assertEqual(baseline["model"], "alias")
        self.assertEqual(baseline["runtime_version"], "2.3")
        self.assertEqual(baseline["trials"][0]["metrics"]["actual_models"], first)
        self.assertEqual(
            baseline["actual_models"], {"target": ["a", "b", "c"], "judge": first["judge"]}
        )
        self.assertEqual(data["candidate"]["runtime_version"], "1.2")
        self.assertEqual(data["candidate"]["actual_models"], {})
        for key in ("html", "markdown"):
            rendered = files[key].read_text(encoding="utf-8")
            for value in ("运行态 test 2.3", "配置模型", "Target 实际模型", "a、b、c"):
                self.assertIn(value, rendered)
            self.assertNotIn("<img>", rendered)
            if key == "markdown":
                self.assertNotIn("![x]", rendered)

    def test_invalid_model_metadata(self):
        job = self.make_job("invalid", ["pass"])
        for value in ([], {"target": "alias"}, {"judge": [{}]}, {"credentials": ["secret"]}):
            set_models(folder(job), value)
            self.invoke(job, error="actual_models")
        self.assertFalse((job / "reports").exists())

    def test_scored_trial_must_supply_its_own_reason(self):
        job = self.make_job("incomplete", ["pass"])
        update(folder(job) / "result.json", reason=None, error={"message": "only an error"})
        self.invoke(job, error="reason")
        self.assertFalse((job / "reports").exists())

    def test_invalid_archives_do_not_publish(self):
        job = self.make_job("broken", ["pass", "fail"])
        path = folder(job) / "result.json"
        for value in (True, -1, 1.2):
            update(path, reward=value)
            self.invoke(job, error="reward")
        # Even two valid indices must not be swapped across trial folders.
        update(path, reward=1, repeat_index=2)
        update(folder(job, repeat=2) / "result.json", repeat_index=1)
        self.invoke(job, error="repeat_index")
        update(folder(job, repeat=2) / "result.json", repeat_index=2)
        path.write_text('{"reward":NaN}', encoding="utf-8")
        self.invoke(job, error="NaN")
        update(job / "manifest.json", repeat=0)
        self.invoke(job, error="repeat")
        self.assertFalse((job / "reports").exists())

    def test_reject_links_outside_job(self):
        job = self.make_job("one", ["pass"])
        other = self.make_job("two", ["pass"])
        link_directory(job / "reports", other)
        self.invoke(job, error="符号链接")
        self.assertFalse((other / "summary.json").exists())
        if os.name == "nt":
            (job / "reports").rmdir()
        else:
            (job / "reports").unlink()
        target = folder(job) / "target"
        shutil.rmtree(target)
        link_directory(target, folder(other) / "target")
        self.invoke(job, error="符号链接")

    def test_concurrent_calls_keep_distinct_reports(self):
        job = self.make_job("concurrent", ["pass"])
        with ThreadPoolExecutor(max_workers=3) as pool:
            runs = list(pool.map(self.invoke, [job] * 3))
        self.assertEqual(len({paths["report_dir"] for _, paths in runs}), 3)
        self.assertEqual(len({paths["summary"].read_bytes() for _, paths in runs}), 1)


if __name__ == "__main__":
    unittest.main()

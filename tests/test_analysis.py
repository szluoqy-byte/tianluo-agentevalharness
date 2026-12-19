"""FR-ANA-01..03: independent offline contract tests using only standard result files."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skills" / "tianluo-eval-analysis"
STAMP = "2026-12-19T09:00:00+08:00"


def write(path, **fields):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def update(path, **fields):
    write(path, **(read(path) | fields))


def folder(job, task="ticket", repeat=1):
    return job / "trials" / task / f"trial-{repeat:03d}"


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        installed = self.home / "临时安装" / SKILL.name
        shutil.copytree(SKILL, installed, ignore=shutil.ignore_patterns("__pycache__"))
        self.entry = installed / "scripts" / "analyze.py"

    def invoke(self, old, new=None, *, error=None):
        cmd = [sys.executable, "-S", "-B", self.entry, "--job", old]
        if new:
            cmd += ["--compare", new]
        result = subprocess.run(
            cmd,
            cwd=self.home,
            text=True,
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
                "snapshot_path": f"snapshot/{task}",
            }
            for task in tasks
        ]
        write(
            job / "manifest.json",
            job_id=name,
            created_at=STAMP,
            tasks=plan,
            runtime_type="test",
            adapter_version="0.1",
            protocol_version="1.0",
        )
        write(
            job / "config.json",
            job_id=name,
            mode=mode,
            judge_concurrency=5,
            target_concurrency=10,
            tasks_path="/abs/dataset",
            workspace="/abs/work",
            repeat=len(outcomes),
        )
        n = len(tasks) * len(outcomes)
        write(
            job / "status.json",
            job_id=name,
            updated_at=STAMP,
            state="FINISHED",
            phase_counts={},
            report_state="pending",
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
                )
                write(
                    trial / "metrics.json",
                    target_duration_sec=repeat,
                    judge_duration_sec=None,
                    user_duration_sec=0.1,
                    total_duration_sec=repeat + 1,
                    token_usage={"target": {"input": repeat}, "user": {"output": 0}},
                )
                if scored:
                    write(trial / "verifier/reward-details.json", reason="核对工单")
        return job

    def test_single_job_and_reanalysis(self):
        job = self.make_job("初始任务", ["pass", "fail", "TIMEOUT", "CANCELLED", "PREPARE_ERROR"])
        update(folder(job) / "result.json", cleanup_status="failed")
        data, paths = self.invoke(job)
        self.assertEqual(paths["report_dir"], job / "reports")
        self.assertEqual(data["overall_pass_rate"], 0.2)
        self.assertEqual(data["valid_pass_rate"], 0.5)
        self.assertEqual(data["valid_evaluation_rate"], 0.4)
        self.assertEqual(data["completion_rate"], 1)
        self.assertAlmostEqual(data["average_reward"], 0.4)
        self.assertEqual(data["cleanup_failures"], 1)
        self.assertEqual(data["failed"], 1)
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
            self.assertIn(
                "../../trials/ticket/trial-001/target/evidence.json",
                next_paths[filename].read_text(),
            )

    def test_rejudge_keeps_denominator_and_unknown(self):
        job = self.make_job("重评", ["pass"] * 8 + ["INSUFFICIENT_EVIDENCE"] * 2, "rejudge")
        update(folder(job) / "metrics.json", actual_models={"judge": ["judge-model"]})
        data, files = self.invoke(job)
        self.assertEqual(data["actual_models"], {"judge": ["judge-model"]})
        self.assertNotIn("Target 实际模型", files["markdown"].read_text())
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
            rendered = files[key].read_text()
            self.assertIn("-50.0 个百分点", rendered)
            self.assertIn("5/10", rendered)
            self.assertIn("TIMEOUT", rendered)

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
        self.assertIn("未完成", files["html"].read_text())
        self.assertTrue(files["report_dir"].name.startswith("partial-"))
        self.assertFalse((job / "reports" / "summary.json").exists())

    def test_hostile_text_and_local_links(self):
        job = self.make_job("test", ["pass"], tasks=("x #1",))
        result = folder(job, "x #1") / "result.json"
        update(result, reason='<img src=x onerror="alert(1)">\n![exfil](https://example.com) |')
        data, paths = self.invoke(job)
        self.assertIn("onerror", data["trials"][0]["reason"])
        for key in ("html", "markdown"):
            source = paths[key].read_text()
            self.assertIn("x%20%231", source)
            self.assertNotIn("<img", source)
            if key == "markdown":
                self.assertNotIn("![exfil]", source)
        update(result, evidence_path="../../other/file.html")
        self.invoke(job, error="evidence_path")

    def test_report_identifies_configured_model_and_omits_provider_secrets(self):
        one = self.make_job("model-one", ["pass"])
        two = self.make_job("model-two", ["pass"])
        update(
            one / "manifest.json", model_config={"model": "test/test-model", "key": "private-key"}
        )
        update(two / "manifest.json", model_config={"model": "<script>unsafe</script>"})
        for candidate in (None, two):
            _, files = self.invoke(one, candidate)
            for key in ("summary", "markdown", "html"):
                source = files[key].read_text()
                self.assertIn("test/test-model", source)
                self.assertNotIn("private-key", source)
                if candidate and key != "summary":
                    self.assertNotIn("<script>", source)
                    self.assertIn("&lt;script&gt;", source)

    def test_runtime_and_actual_models_by_role(self):
        job = self.make_job("runtime", ["pass", "TIMEOUT"])
        update(job / "manifest.json", runtime_version="2.3", model_config={"model": "alias"})
        first = {"target": ["a", "b"], "user": [], "judge": ["<img>![x](url)"]}
        update(folder(job) / "metrics.json", actual_models=first)
        update(folder(job, repeat=2) / "metrics.json", actual_models={"target": ["b", "c"]})
        legacy = self.make_job("legacy", ["pass"])
        update(legacy / "manifest.json", model_config={"model": "configured-only"})
        data, files = self.invoke(job, legacy)
        baseline = data["baseline"]
        self.assertEqual(baseline["model"], "alias")
        self.assertEqual(baseline["runtime_version"], "2.3")
        self.assertEqual(baseline["adapter_version"], "0.1")
        self.assertEqual(baseline["trials"][0]["metrics"]["actual_models"], first)
        self.assertEqual(
            baseline["actual_models"], {"target": ["a", "b", "c"], "judge": first["judge"]}
        )
        self.assertIsNone(data["candidate"]["runtime_version"])
        self.assertEqual(data["candidate"]["actual_models"], {})
        for key in ("html", "markdown"):
            rendered = files[key].read_text()
            for value in ("运行态 test 2.3", "适配器版本 0.1", "配置模型", "Target 实际模型", "a、b、c"):
                self.assertIn(value, rendered)
            self.assertNotIn("<img>", rendered)
            if key == "markdown":
                self.assertNotIn("![x]", rendered)

    def test_invalid_model_metadata(self):
        job = self.make_job("invalid", ["pass"])
        for value in ([], {"target": "alias"}, {"judge": [{}]}, {"credentials": ["secret"]}):
            update(folder(job) / "metrics.json", actual_models=value)
            self.invoke(job, error="actual_models")
        self.assertFalse((job / "reports").exists())

    def test_invalid_archives_do_not_publish(self):
        job = self.make_job("broken", ["pass", "fail"])
        path = folder(job) / "result.json"
        for value in (True, -1, 1.2):
            update(path, reward=value)
            self.invoke(job, error="reward")
        update(path, reward=1, repeat_index=2)
        self.invoke(job, error="repeat_index")
        path.write_text('{"reward":NaN}', encoding="utf-8")
        self.invoke(job, error="NaN")
        update(job / "manifest.json", protocol_version="2.0")
        self.invoke(job, error="不支持的协议")
        self.assertFalse((job / "reports").exists())

    def test_reject_links_outside_job(self):
        job = self.make_job("one", ["pass"])
        other = self.make_job("two", ["pass"])
        (job / "reports").symlink_to(other, target_is_directory=True)
        self.invoke(job, error="符号链接")
        self.assertFalse((other / "summary.json").exists())
        (job / "reports").unlink()
        target = folder(job) / "target"
        shutil.rmtree(target)
        target.symlink_to(folder(other) / "target", target_is_directory=True)
        self.invoke(job, error="符号链接")

    def test_concurrent_calls_keep_distinct_reports(self):
        job = self.make_job("concurrent", ["pass"])
        with ThreadPoolExecutor(max_workers=3) as pool:
            runs = list(pool.map(self.invoke, [job] * 3))
        self.assertEqual(len({paths["report_dir"] for _, paths in runs}), 3)
        self.assertEqual(len({paths["summary"].read_bytes() for _, paths in runs}), 1)


if __name__ == "__main__":
    unittest.main()

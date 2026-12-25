import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cli_environment import isolated_environment, requested_judge_skill, temporary_project

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import catalog
from runtime.core.evaluator import parse_reply, validate
from runtime.core.store import read


def result(job, task="total-001", index=1):
    return read(job / "trials" / task / f"trial-{index:03d}/result.json")


class Runtime(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(temporary_project())).resolve()
        self.run = self.root / "skills/tianluo-eval-run"
        self.cli = self.run / "scripts/run.py"
        self.tasks = self.root / "dataset"
        self.env = dict(isolated_environment(self.root), TL_FIXTURE="1")
        shutil.copytree(ROOT / "examples/single", self.tasks)
        shutil.copytree(ROOT / "skills/tianluo-eval-run", self.run)
        shutil.copytree(
            ROOT / "skills/tianluo-eval-analysis", self.run.parent / "tianluo-eval-analysis"
        )
        self.adapters = self.cli.parent / "runtime/adapters"
        shutil.copy2(ROOT / "tests/fixture_adapter.py", self.adapters / "fixture.py")
        self.asset = self.tasks / "tasks/total-001"
        self.judge_script = self.asset / "tests/judge.py"

    def use_judge(self):
        self.judge_script.unlink()
        skill = self.asset / "tests/judge-skill"
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: grade-sum\ndescription: 核对结果\n---\n检查最终回答是否为 42。\n",
            encoding="utf-8",
        )

    def add_unused_adapter(self):
        (self.adapters / "unused.py").write_text(
            '"""Unused driver"""\nraise RuntimeError("unexpected import")\n'
            'class UnusedAdapter:\n    type = "unused"\n    private_dir = ".unused"\n'
            '    signals = ("TL_UNUSED",)\n', encoding="utf-8"
        )

    def call(self, *args, expect=0):
        proc = subprocess.run(
            [sys.executable, str(self.cli), *map(str, args)],
            env=self.env,
            cwd=self.root,
            capture_output=True,
            check=False,
            encoding="utf-8",
            timeout=50,
        )
        self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
        return json.loads(proc.stdout if proc.stdout else proc.stderr)

    def start(self, *args, tasks=None, case="", expect=0):
        self.env["FIX_CASE"] = case
        data = self.call("start", "--tasks", tasks or self.tasks, *args, expect=expect)
        return Path(data["job_dir"])

    def run_both_judges(self, reply):
        """Return identical JSON through a native Judge reply and a local reward file."""
        self.use_judge()
        script = shutil.copytree(self.asset, self.asset.parent / "script") / "tests/judge.py"
        script.write_text(
            "from pathlib import Path\n"
            f"Path('output/reward.json').write_text({reply!r}, encoding='utf-8')\n",
            encoding="utf-8",
        )
        self.env["FIX_JUDGE_REPLY"] = reply
        job = self.start()
        del self.env["FIX_JUDGE_REPLY"]
        return job

    def analyze(self, job):
        self.assertFalse((job / "reports").exists())
        cli = self.run.parent / "tianluo-eval-analysis/scripts/analyze.py"
        proc = subprocess.run(
            [sys.executable, cli, "--job", job, "--report"], check=True, capture_output=True, timeout=10
        )
        return read(Path(json.loads(proc.stdout)["summary"]))

    def events(self):
        return [json.loads(l) for l in (self.root / "events").read_text(encoding="utf-8-sig").splitlines()]

    def wait(self, job, predicate):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            status = read(job / "status.json")
            if predicate(status):
                return status
            time.sleep(0.05)
        self.fail(str(status))

    def test_single_markdown_task_does_not_run_or_copy_siblings(self):
        self.use_judge()
        self.assertFalse((self.asset / "task.toml").exists())
        other = shutil.copytree(self.asset, self.asset.parent / "other")
        job = self.start(tasks=self.asset)
        self.assertEqual(read(job / "status.json")["planned"], 1)
        self.assertEqual(result(job)["verdict"], "pass")
        self.assertFalse((job / "snapshot/tasks/other").exists())
        self.assertFalse((job / "trials/other").exists())
        self.assertEqual([e["role"] for e in self.events() if e["kind"] == "open"], ["target", "judge"])
        # Selecting from a previous snapshot also keeps the original task scope.
        batch = self.start()
        selected = self.start(tasks=batch / "snapshot/tasks" / other.name)
        self.assertEqual(result(selected, other.name)["verdict"], "pass")
        self.assertEqual(read(selected / "status.json")["planned"], 1)

    def test_finished_job_and_analysis_do_not_reconnect_to_host(self):
        job = self.start()
        self.env["FIX_ID"] = "different"
        events = self.events()
        self.assertEqual(self.call("resume", "--job", job)["state"], "FINISHED")
        self.assertEqual(self.analyze(job)["passed"], 1)
        self.assertEqual(self.events(), events)

    def test_judge_script_has_final_say_and_can_rejudge_without_a_host(self):
        parent = self.start(case="wrong_sum")
        trial = parent / "trials/total-001/trial-001"
        self.assertEqual(read(trial / "target/response.json")["text"], "41")
        score = result(parent)
        self.assertEqual((score["grading_mode"], score["verdict"], score["reward"]), ("script", "fail", 0))
        self.assertEqual(score["judge_metrics"], {"decimal_only": 1})
        self.assertEqual(score["reason"], read(trial / "work/judge/output/reward.json")["reason"])
        self.assertEqual(score["metrics"]["actual_models"], {"target": ["fixture/observed"]})
        self.assertEqual(set(score["metrics"]["token_usage"]), {"target"})
        self.assertFalse((trial / "judge").exists())
        checkpoint = read(trial / "checkpoint.json")
        self.assertEqual(set(checkpoint["sessions"]), {"target"})
        self.assertEqual(checkpoint["judge_script_id"], read(trial / "judge.json")["run_id"])
        events = self.events()
        self.assertEqual([e["role"] for e in events if e["kind"] == "open"], ["target"])
        del self.env["TL_FIXTURE"]
        child = Path(self.call("rejudge", "--job", parent)["job_dir"])
        self.assertEqual(result(child)["verdict"], "fail")
        self.assertEqual(result(child)["judge_metrics"], score["judge_metrics"])
        self.assertEqual(self.events(), events)
        report = self.analyze(child)
        self.assertEqual(report["runtime_type"], "local-python")
        self.assertEqual(report["actual_models"], {})
        self.assertEqual(report["token_usage"], {})
        self.assertEqual(report["grading_modes"], {"script": 1})

    def test_both_judges_keep_custom_metrics_separate_from_runtime_metrics(self):
        metrics = {"检查数": 12, "delta": -1.5, "reward": 0, "token_usage": 4}
        reply = json.dumps({
            "verdict": "fail", "reward": 0.99, "reason": "缺少确认", "judge_metrics": metrics,
        }, indent=2)
        job = self.run_both_judges(reply)
        for task, mode in (("total-001", "judge"), ("script", "script")):
            score = result(job, task)
            self.assertEqual(score["grading_mode"], mode)
            self.assertEqual((score["verdict"], score["reward"], score["reason"]), ("fail", 0.99, "缺少确认"))
            self.assertEqual(score["judge_metrics"], metrics)
            self.assertEqual(score["metrics"]["token_usage"]["target"], {"input": 12, "output": 7})
            trial = job / "trials" / task / "trial-001"
            self.assertEqual((trial / "work/judge/output/reward.json").exists(), mode == "script")
        report = self.analyze(job)
        self.assertEqual(report["average_reward"], 0.99)
        self.assertEqual(report["judge_metrics"]["检查数"], {
            "count": 2, "task_count": 2, "mean": 12, "min": 12, "max": 12,
        })
        self.assertEqual(report["judge_metrics"]["reward"]["mean"], 0)
        self.assertEqual(report["judge_metrics"]["token_usage"]["mean"], 4)
        self.assertEqual(report["token_usage"]["target.input"]["sum"], 24)

        child = Path(self.call("rejudge", "--job", job)["job_dir"])
        self.assertNotIn("judge_metrics", result(child))
        self.assertEqual(result(child, "script")["judge_metrics"], metrics)
        self.assertEqual(self.analyze(child)["judge_metrics"]["检查数"]["count"], 1)
        self.assertEqual(result(job)["judge_metrics"], metrics)

    def test_invalid_metric_discards_the_decision_on_both_paths(self):
        job = self.run_both_judges(
            '{"verdict":"pass","reward":1,"reason":"ok","judge_metrics":{"count":4,"bad":1e999}}'
        )
        for task in ("total-001", "script"):
            score = result(job, task)
            self.assertEqual(score["outcome"], "EVALUATION_ERROR")
            self.assertIn("judge_metrics", score["error"]["message"])
            self.assertIsNone(score["reward"])
            self.assertIsNone(score["verdict"])
            self.assertNotIn("judge_metrics", score)

    def test_mixed_scoring_and_changed_rejudge_follow_judge_dir(self):
        other = shutil.copytree(self.asset, self.asset.parent / "other")
        shared = shutil.copytree(ROOT / "examples/hybrid/tasks/notice-001/tests", self.tasks / "shared/grader")
        (other / "task.toml").write_text('judge_dir = "../../shared/grader"\n', encoding="utf-8")
        entry = shared / "judge.py"
        shutil.copy2(self.judge_script, shared / "helper.py")
        # Neither a dormant local judge.py nor any helper is an automatic entry point.
        parent = self.start(case="wrong_sum")
        plan = read(parent / "manifest.json")
        self.assertEqual({t["task_id"]: t["grading_mode"] for t in plan["tasks"]},
                         {"total-001": "script", "other": "judge"})
        self.assertEqual(result(parent)["reward"], 0)
        self.assertEqual(result(parent, "other")["reward"], 0.75)
        self.assertFalse((parent / "trials/other/trial-001/work/judge/output/reward.json").exists())
        self.assertEqual(self.analyze(parent)["grading_modes"], {"script": 1, "judge": 1})
        events = self.events()
        self.assertCountEqual([e["role"] for e in events if e["kind"] == "open"], ["target", "target", "judge"])
        args = ("rejudge", "--job", parent, "--tasks", self.tasks, "--changed")
        del self.env["TL_FIXTURE"]
        entry.write_text(
            "import sys\nfrom pathlib import Path\nfrom helper import main\nmain(Path(sys.argv[1]))\n",
            encoding="utf-8",
        )
        child = Path(self.call(*args)["job_dir"])
        self.assertEqual(read(child / "status.json")["planned"], 1)
        self.assertEqual(result(child, "other")["grading_mode"], "script")
        self.assertEqual(result(child, "other")["reward"], 0)
        self.assertFalse((child / "trials/other/trial-001/work/judge/tests/judge-skill").exists())
        self.assertEqual(self.events(), events)
        entry.unlink()
        self.assertEqual(self.call(*args)["state"], "NO_CHANGES")
        self.env["TL_FIXTURE"] = "1"
        self.use_judge()
        changed = Path(self.call(*args)["job_dir"])
        self.assertEqual(result(changed)["grading_mode"], "judge")
        self.assertEqual(result(changed)["reward"], 0.75)
        self.assertEqual([e["role"] for e in self.events()[len(events):] if e["kind"] == "open"], ["judge"])

    def test_script_ignores_inactive_skill_during_execution_and_incremental_rejudge(self):
        skill = self.asset / "tests/judge-skill"
        skill.mkdir()
        entry = skill / "SKILL.md"
        entry.write_text("故意写入无效的技能说明，42 判零分", encoding="utf-8")
        parent = self.start()
        self.assertEqual(result(parent)["reward"], 1)
        work = parent / "trials/total-001/trial-001/work/judge"
        self.assertFalse((work / "tests/judge-skill").exists())
        self.assertFalse((work / ".fixture").exists())
        original = self.events()
        del self.env["TL_FIXTURE"]
        entry.write_text("只改动闲置的评分说明", encoding="utf-8")
        args = ("rejudge", "--job", parent, "--tasks", self.tasks, "--changed")
        self.assertEqual(self.call(*args)["state"], "NO_CHANGES")
        self.judge_script.write_text(
            self.judge_script.read_text(encoding="utf-8").replace('== "42"', '== "43"'), encoding="utf-8"
        )
        changed = Path(self.call(*args)["job_dir"])
        self.assertEqual(result(changed)["verdict"], "fail")
        self.assertEqual(result(parent)["verdict"], "pass")
        self.assertEqual(self.events(), original)

    def test_judge_script_context_and_filtered_environment(self):
        self.env["FIXTURE_SECRET"] = "private"
        self.judge_script.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            "assert 'FIXTURE_SECRET' not in os.environ\n"
            "assert len(sys.argv) == 2 and Path(sys.argv[1]) == Path.cwd() / 'eval-context.json'\n"
            "context = json.loads(Path(sys.argv[1]).read_bytes())\n"
            "assert Path(context['response_path']) == Path.cwd() / 'input/response.json'\n"
            "assert Path(context['output_dir']) == Path.cwd() / 'output'\n"
            "assert Path(__file__) == Path.cwd() / 'tests/judge.py'\n"
            "assert not (Path.cwd() / 'tests/judge-skill').exists()\n"
            "print('脚本输出')\n"
            """Path('output/reward.json').write_text('{"verdict":"fail","reward":0.8,"reason":"部分正确"}')\n""",
            encoding="utf-8",
        )
        workspace = self.root / "中文 workspace"
        workspace.mkdir()
        job = self.start("--workspace", workspace)
        self.assertEqual((result(job)["verdict"], result(job)["reward"]), ("fail", 0.8))
        log = job / "trials/total-001/trial-001/judge.log"
        self.assertEqual(log.read_text(encoding="utf-8").strip(), "脚本输出")

    def test_judge_script_failure_never_falls_back_to_judge(self):
        valid = '{"verdict":"pass","reward":1,"reason":"ok"}'
        for data, exit_code in ((valid, 7), (None, 0), ("{", 0), (valid.replace("1", "true"), 0),
                                (valid.replace("1", "2"), 0), (valid.replace("1", '0,"reward":1'), 0)):
            with self.subTest(data=data, exit_code=exit_code):
                script = "from pathlib import Path\n"
                if data is not None:
                    script += f"Path('output/reward.json').write_text({data!r})\n"
                self.judge_script.write_text(script + f"raise SystemExit({exit_code})\n", encoding="utf-8")
                job = self.start()
                score = result(job)
                self.assertEqual(score["outcome"], "EVALUATION_ERROR")
                self.assertIsNone(score["verdict"])
                self.assertIsNone(score["reward"])
                self.assertEqual(read(job / "trials/total-001/trial-001/judge.json")["exit_code"], exit_code)
        self.assertFalse(any(e.get("role") == "judge" for e in self.events()))

    def test_judge_script_insufficient_keeps_the_existing_evidence_policy(self):
        self.judge_script.write_text(
            "from pathlib import Path\n"
            """Path('output/reward.json').write_text('{"insufficient":"缺少产物"}')\n""",
            encoding="utf-8",
        )
        job = self.start()
        self.assertEqual(result(job)["outcome"], "EVALUATION_ERROR")
        self.assertIsNone(result(job)["reward"])
        child = Path(self.call("rejudge", "--job", job)["job_dir"])
        self.assertEqual(result(child)["outcome"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result(child)["reason"], "缺少产物")
        self.assertIsNone(result(child)["reward"])
        self.assertFalse(any(e.get("role") == "judge" for e in self.events()))

    def test_judge_script_timeout_and_cancellation_stop_before_cleanup(self):
        self.judge_script.write_text("import time, pathlib\npathlib.Path('running').touch()\ntime.sleep(30)\n")
        (self.asset / "environment").mkdir()
        (self.asset / "environment/cleanup.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "assert json.loads(Path('../../judge.json').read_bytes())['exit_code'] != 0\n"
        )
        timed = self.start("--judge-timeout", "0.6")
        self.assertEqual(result(timed)["outcome"], "EVALUATION_ERROR")
        self.assertIn("judge.py", result(timed)["error"]["message"])
        cmd = [sys.executable, self.cli, "start", "--tasks", self.tasks]
        with subprocess.Popen(cmd, cwd=self.root, stderr=subprocess.PIPE, stdout=subprocess.PIPE,
                              encoding="utf-8", env=self.env) as proc:
            try:
                cancelled = Path(proc.stderr.readline().strip().removeprefix("job_dir="))
                self.wait(cancelled, lambda s: (cancelled / "trials/total-001/trial-001/work/judge/running").exists())
                self.call("cancel", "--job", cancelled)
                stdout, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, stderr)
                self.assertEqual(json.loads(stdout)["state"], "CANCELLED")
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(result(cancelled)["outcome"], "CANCELLED")
        for job in (timed, cancelled):
            trial = job / "trials/total-001/trial-001"
            self.assertTrue((trial / "work/judge/running").exists())
            self.assertNotEqual(read(trial / "judge.json")["exit_code"], 0)
            self.assertEqual(result(job)["cleanup_status"], "succeeded")
            self.assertIsNone(result(job)["reward"])
        self.assertFalse(any(e.get("role") == "judge" for e in self.events()))

    def test_rejudge_rejects_mismatched_evidence_before_calling_judge(self):
        parent = self.start()
        response = parent / "trials/total-001/trial-001/target/response.json"
        response.write_text(json.dumps(read(response) | {"session_id": "unrelated"}), encoding="utf-8")
        events = self.events()
        job = Path(self.call("rejudge", "--job", parent)["job_dir"])
        self.assertEqual(result(job)["outcome"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(self.events(), events)

    def test_rejudge_only_forwards_consistent_original_conversations(self):
        parent = self.start("--repeat", "4", tasks=ROOT / "examples/owner")
        for i, key in enumerate(("first", "last", "missing"), 1):
            path = parent / f"trials/owner-001/trial-{i:03d}/target/conversation.json"
            data = read(path)
            if key == "missing":
                data["messages"].pop()
            else:
                data["messages"][0 if key == "first" else -1]["text"] = "别的试次"
            path.write_text(json.dumps(data), encoding="utf-8")
        before = len(self.events())
        report = self.call("rejudge", "--job", parent)
        self.assertEqual(report["result_counts"], {"INSUFFICIENT_EVIDENCE": 3, "pass": 1})
        self.assertEqual([e["role"] for e in self.events()[before:] if e["kind"] == "open"], ["judge"])

    def test_concurrency_and_completion_barrier(self):
        self.use_judge()
        large = os.environ.get("TL_LARGE_TESTS") == "1"
        count, targets, judges = (100, 10, 5) if large else (3, 2, 1)
        for i in range(2, count + 1):
            shutil.copytree(self.asset, self.tasks / "tasks" / f"total-{i:03d}")
        job = self.start("--target-concurrency", targets, "--judge-concurrency", judges)
        status = read(job / "status.json")
        self.assertEqual(status["terminal"], count)
        self.assertEqual(status["result_counts"], {"pass": count})
        self.assertEqual(self.analyze(job)["passed"], count)
        active, roles, peak = {"target": 0, "judge": 0}, {}, {"target": 0, "judge": 0}
        for event in self.events():
            sid = event["sid"]
            if event["kind"] == "open":
                self.assertNotIn(sid, roles)
                role = roles[sid] = event["role"]
                active[role] += 1
                peak[role] = max(peak[role], active[role])
            elif event["kind"] == "stop":
                active[roles[sid]] -= 1
        self.assertEqual(len(roles), count * 2)
        self.assertEqual(active, {"target": 0, "judge": 0})
        self.assertTrue(1 < peak["target"] <= targets)
        self.assertTrue(1 <= peak["judge"] <= judges)

    def test_dialogue_limit_and_leakage(self):
        dataset = ROOT / "examples/ticket"
        for case, replies in (("", 1), ("limit", 5)):
            job = self.start(tasks=dataset, case=case)
            trial = job / "trials/ticket-001/trial-001"
            conversation = read(trial / "target/conversation.json")
            self.assertEqual(conversation["reply_count"], replies)
            self.assertEqual(len(conversation["messages"]), 2 + 2 * replies)
            self.assertEqual(conversation["messages"][-1]["role"], "target")
            self.assertEqual(conversation["messages"][2]["text"], "小王")
            first = (trial / "user/session/turn-001/prompt.txt").read_text(encoding="utf-8")
            self.assertEqual(len(json.loads(first.splitlines()[-1])["messages"]), 2)
            self.assertIn("@stop", first)
            self.assertNotIn("reply ", first)
            self.assertNotIn("@correct", first)
            later = (trial / "user/session/turn-002/prompt.txt").read_text(encoding="utf-8")
            self.assertEqual(json.loads(later.splitlines()[-1]), {"messages": [
                {"role": "target", "text": conversation["messages"][3]["text"]}]})
            self.assertFalse((trial / "work/target/user.md").exists())
            self.assertFalse((trial / "work/judge/output/reward.json").exists())
            score = result(job, "ticket-001")
            self.assertEqual(score["outcome"], "COMPLETED")
            self.assertEqual((score["reward"], score["reason"]), (0.75, "已确认小王"))
        events = self.events()
        self.assertEqual(sum(e["kind"] == "open" for e in events), 6)
        first = next(e for e in events if e["kind"] == "submit")
        self.assertEqual(first["prompt"], (dataset / "tasks/ticket-001/instruction.md").read_text(encoding="utf-8-sig"))

    def test_corrections_are_explicit_private_and_single_use(self):
        profile = self.asset / "user.md"
        profile.write_text("不主动纠正。", encoding="utf-8")
        denied = self.start(case="correct")
        self.assertEqual(result(denied)["outcome"], "EXECUTION_ERROR")
        self.assertEqual(result(denied)["reply_count"], 0)
        profile.write_text("只答追问。\n@correct 负责人说成小李时，更正为小王。\n", encoding="utf-8")
        for case, expected in [("correct", "COMPLETED"), ("repeat_correction", "EXECUTION_ERROR")]:
            job = self.start(case=case)
            trial = job / "trials/total-001/trial-001"
            self.assertEqual(result(job)["outcome"], expected)
            self.assertEqual(read(trial / "checkpoint.json")["remaining_corrections"], [])
            first = (trial / "user/session/turn-001/prompt.txt").read_text(encoding="utf-8")
            self.assertIn("@correct", first)
            convo = read(trial / "target/conversation.json")
            self.assertEqual(convo["reply_count"], 1)
            self.assertEqual(convo["messages"][2]["text"], "小王")
            self.assertNotIn("@correct", str(convo))
            self.assertNotIn("更正为", str(convo))

    def test_judge_reply_requires_evidence_and_verified_skill(self):
        for case in ("unloaded", "bad", "missing"):
            job = self.start(tasks=ROOT / "examples/ticket", case=case)
            score = result(job, "ticket-001")
            self.assertEqual(score["outcome"], "EVALUATION_ERROR")
            self.assertIsNone(score["reward"])
        parent = self.start(tasks=ROOT / "examples/ticket")
        self.env["FIX_CASE"] = "missing"
        rejudged = Path(self.call("rejudge", "--job", parent)["job_dir"])
        score = result(rejudged, "ticket-001")
        self.assertEqual(score["outcome"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(read(rejudged / "status.json")["result_counts"], {"INSUFFICIENT_EVIDENCE": 1})
        self.assertEqual(score["reason"], "不能核实")
        self.assertIsNone(score["reward"])
        self.assertNotIn("judge_metrics", score)

    def test_same_named_skills_are_unique_per_judge_including_repeats_and_rejudge(self):
        self.use_judge()
        other = shutil.copytree(self.asset, self.asset.parent / "other")
        for task in (self.asset, other):
            skill = task / "tests/judge-skill"
            (skill / "scripts/extract.py").write_text(task.name, encoding="utf-8")
        parent = self.start("--repeat", "2", "--judge-concurrency", "4")
        child = Path(self.call("rejudge", "--job", parent)["job_dir"])
        names = set()
        for job in (parent, child):
            self.assertEqual(read(job / "status.json")["result_counts"], {"pass": 4})
            for trial in (job / "trials").glob("*/trial-*"):
                prompt = (trial / "judge/session/turn-001/prompt.txt").read_text(encoding="utf-8")
                name = requested_judge_skill(prompt)
                self.assertNotIn("grade-sum", prompt)
                self.assertNotIn(name, names)
                names.add(name)
                staged, = (trial / "work/judge/.fixture/skills").iterdir()
                self.assertEqual(staged.name, name)
                self.assertIn(f"name: {name}\n", (staged / "SKILL.md").read_text(encoding="utf-8"))
                self.assertEqual((staged / "scripts/extract.py").read_text(encoding="utf-8"), trial.parent.name)
        self.assertEqual(len(names), 8)

    def test_partial_rejudge_and_immutability(self):
        self.use_judge()
        parent = self.start("--repeat", "3")
        (parent / "trials/total-001/trial-001/target/response.json").unlink()
        self.assertEqual(self.analyze(parent)["stability"]["by_k"][-1], {
            "k": 3, "pass_at_k": 1, "pass_hat_k": 1,
        })
        (summary_path,) = parent.glob("reports/*/summary.json")
        before = summary_path.read_bytes()
        (self.asset / "instruction.md").write_text("新题不能覆盖原指令", encoding="utf-8")
        count = len(self.events())
        job = Path(
            self.call("rejudge", "--job", parent, "--tasks", self.tasks)["job_dir"]
        )
        opened = [e["role"] for e in self.events()[count:] if e["kind"] == "open"]
        self.assertEqual(opened, ["judge"] * 2)
        summary = self.analyze(job)
        self.assertEqual(summary["rejudge"]["coverage"], 2 / 3)
        self.assertEqual(summary["stability"]["incomplete"], 1)
        self.assertIsNone(summary["stability"]["mixed_rate"])
        self.assertEqual(summary["stability"]["by_k"][-1], {
            "k": 3, "pass_at_k": None, "pass_hat_k": None,
        })
        self.assertEqual(summary["actual_models"], {"judge": ["fixture/observed"]})
        self.assertIsNone(result(job)["reward"])
        self.assertEqual(summary_path.read_bytes(), before)
        path = job / "trials/total-001/trial-003/work/judge/input/instruction.md"
        self.assertNotIn("新题", path.read_text(encoding="utf-8-sig"))

    def test_changed_rejudge_freezes_only_changed_rules_and_resumes_once(self):
        self.use_judge()
        other = self.asset.parent / "total-002"
        shutil.copytree(self.asset, other)
        parent = self.start("--repeat", "2")
        before = len(self.events())
        args = ("rejudge", "--job", parent, "--changed")
        self.call(*args, expect=2)
        self.call(*args, "--tasks", other, expect=2)
        (self.asset / "instruction.md").write_text("修改题目不触发规则重评", encoding="utf-8")
        del self.env["TL_FIXTURE"]
        skipped = self.call(*args, "--tasks", self.tasks)
        self.assertEqual(skipped, {"job_dir": None, "state": "NO_CHANGES", "planned": 0})
        self.assertEqual(list(parent.parent.iterdir()), [parent])
        self.env.update(TL_FIXTURE="1", FIX_CASE="blocked_judge")
        rule = other / "tests/judge-skill/scripts/extract.py"
        with rule.open("a", encoding="utf-8") as f:
            f.write("\n# update\n")
        partial = self.call(*args, "--tasks", self.tasks, "--judge-concurrency", "1", expect=1)
        child = Path(partial["job_dir"])
        self.assertEqual((partial["planned"], partial["parent_planned"]), (2, 4))
        self.assertFalse((child / "snapshot/tasks/total-001").exists())
        self.assertTrue((child / "snapshot/tasks/total-002/tests/judge-skill/scripts/extract.py").is_file())
        self.env["FIX_CASE"] = ""
        finished = self.call("resume", "--job", child)
        self.assertEqual(finished["result_counts"], {"pass": 2})
        opened = [e["role"] for e in self.events()[before:] if e["kind"] == "open"]
        self.assertEqual(opened, ["judge", "judge"])
        self.assertEqual(self.call("rejudge", "--job", child)["result_counts"], {"pass": 2})

    def test_shared_grading_reference_changes_affect_all_consumers(self):
        shutil.copytree(self.asset, self.asset.parent / "other")
        parent = self.start()
        references = self.tasks / "shared/references"
        references.mkdir(parents=True)
        (references / "rule.md").write_text("规则", encoding="utf-8")
        changed = self.call("rejudge", "--job", parent, "--tasks", self.tasks, "--changed")
        self.assertEqual(changed["result_counts"], {"pass": 2})

    def test_cli_privacy_and_snapshot(self):
        self.use_judge()
        secret_names = {"FIXTURE_SECRET"}
        excluded = {".git", ".FIXTURE"}
        for spec in catalog().values():
            secret_names.update(spec.secrets)
            excluded.add(spec.private_dir)
        self.env.update(dict.fromkeys(secret_names, "not-for-scripts"))
        scripts = self.asset / "environment"
        scripts.mkdir()
        with (self.asset / "task.toml").open("a", encoding="utf-8") as config:
            config.write(
                '\nprepare = "environment/prepare.py"\n'
                'cleanup = "environment/cleanup.py"\n'
            )
        check = (
            "import os\n"
            f"assert not {secret_names!r}.intersection(os.environ)\n"
            "assert os.environ['TL_TASK_ID'] == 'total-001'\n"
        )
        (scripts / "prepare.py").write_text(
            check + f"for d in {excluded!r}:\n"
            "    os.makedirs('nested/' + d, exist_ok=True)\n", encoding="utf-8"
        )
        (scripts / "cleanup.py").write_text(check, encoding="utf-8")
        instruction = "请计算 17 + 25。\r\n只回复数字。\r\n"
        (self.asset / "instruction.md").write_bytes(instruction.encode("utf-8-sig"))
        entry = self.asset / "tests/judge-skill/SKILL.md"
        canonical = (
            "---\ndescription: 保留 grade-sum\nname: 'grade-sum'\n---\n"
            "检查最终回答是否为 42。\nname: grade-sum\n"
        )
        entry.write_text(canonical, encoding="utf-8-sig", newline="\r\n")
        original = entry.read_bytes()
        work = self.root / "中文 workspace"
        work.mkdir()
        self.env.update(PYTHONIOENCODING="cp936", PYTHONUTF8="0")
        job = self.start("--workspace", work)
        self.assertEqual(result(job)["cleanup_status"], "succeeded")
        self.assertEqual(result(job)["verdict"], "pass")
        trial = job / "trials/total-001/trial-001"
        self.assertEqual((trial / "target/instruction.md").read_bytes(), instruction.encode())
        self.assertEqual((trial / "work/judge/input/instruction.md").read_bytes(), instruction.encode())
        snapshot = job / "snapshot/tasks/total-001/tests/judge-skill/SKILL.md"
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertEqual(entry.read_bytes(), original)
        staged, = (trial / "work/judge/.fixture/skills").iterdir()
        expected = canonical.replace("name: 'grade-sum'", f"name: {staged.name}")
        self.assertEqual((staged / "SKILL.md").read_bytes(), expected.encode())
        self.assertEqual(result(job)["evidence_path"], "trials/total-001/trial-001/target/evidence.json")
        self.assertEqual(list((trial / "target/artifacts/nested").iterdir()), [])
        self.assertTrue((trial / "target/artifacts/answer.txt").is_file())
        manifest = read(job / "manifest.json")
        self.assertEqual(manifest["runtime_type"], "fixture")
        self.assertEqual(manifest["runtime_version"], "3.2.1")
        self.assertEqual(manifest["model"], "fixture/configured")
        metrics = result(job)["metrics"]
        self.assertEqual(metrics["token_usage"]["target"], {"input": 12, "output": 7})
        models = {"target": ["fixture/observed"], "judge": ["fixture/observed"]}
        self.assertEqual(metrics["actual_models"], models)
        self.assertEqual(self.analyze(job)["actual_models"], models)

    def test_environment_and_script_score_survives_cleanup_failure(self):
        scripts = self.asset / "environment"
        scripts.mkdir()
        (scripts / "prepare.py").write_text("raise SystemExit(1)", encoding="utf-8")
        (scripts / "cleanup.py").write_text("raise SystemExit(1)", encoding="utf-8")
        job = self.start()
        self.assertEqual(result(job)["outcome"], "PREPARE_ERROR")
        self.assertEqual(result(job)["cleanup_status"], "failed")
        self.assertEqual(read(job / "status.json")["result_counts"], {"PREPARE_ERROR": 1})
        self.assertEqual(read(job / "status.json")["cleanup_failures"], 1)
        self.assertFalse((self.root / "events").exists())
        # A file from prepare must never be mistaken for an already completed cleanup.
        (scripts / "prepare.py").write_text(
            'import os, pathlib\n'
            """(pathlib.Path(os.environ["TL_OUTPUT_DIR"]) / "cleanup.json").write_text('{"exit_code": 0}')""",
            encoding="utf-8",
        )
        job = self.start()
        self.assertEqual(result(job)["cleanup_status"], "failed")
        self.assertEqual(result(job)["reward"], 1)
        self.assertEqual(read(job / "status.json")["result_counts"], {"pass": 1})

    def test_safety_boundaries_and_timeout(self):
        for case in ("permission", "bad_user"):
            job = self.start(tasks=ROOT / "examples/ticket", case=case)
            self.assertEqual(result(job, "ticket-001")["outcome"], "EXECUTION_ERROR")
        job = self.start("--target-timeout", ".1", case="wait")
        self.assertEqual(result(job)["outcome"], "TIMEOUT")
        self.assertFalse(any(e.get("role") == "judge" for e in self.events()))

    def test_host_managed_cancel_no_replay(self):
        cmd = [sys.executable, self.cli, "start", "--tasks", self.tasks,
               "--repeat", "4", "--target-concurrency", "1"]
        with subprocess.Popen(cmd, cwd=self.root, stderr=subprocess.PIPE, stdout=subprocess.PIPE,
                              encoding="utf-8", env=dict(self.env, FIX_CASE="wait")) as proc:
            try:
                line = proc.stderr.readline().strip()
                self.assertTrue(line.startswith("job_dir="), line)
                job = Path(line.removeprefix("job_dir="))
                self.wait(job, lambda s: (self.root / "events").exists())
                self.assertEqual(self.call("status", "--job", job)["state"], "RUNNING")
                self.call("resume", "--job", job, expect=2)
                self.call("cancel", "--job", job)
                stdout, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, stderr)
                self.assertEqual(json.loads(stdout)["state"], "CANCELLED")
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual([result(job, index=i)["outcome"] for i in range(1, 5)], ["CANCELLED"] * 4)
        self.assertEqual(sum(e["kind"] == "submit" for e in self.events()), 1)

    def test_unconfirmed_stop_then_resume(self):
        self.use_judge()
        job = self.start(case="blocked", expect=1)
        self.assertEqual(result(job)["cleanup_status"], "blocked")
        self.env["FIX_ID"] = "changed"
        self.call("resume", "--job", job, expect=2)
        self.env.pop("FIX_ID")
        self.env["FIX_CASE"] = ""
        self.call("resume", "--job", job)
        self.assertEqual(result(job)["outcome"], "COMPLETED")
        count = len(self.events())
        self.call("resume", "--job", job)
        self.assertEqual(len(self.events()), count)
        self.assertEqual(sum(e["kind"] == "open" for e in self.events()), 2)

    def test_resume_after_judge_reply_does_not_ask_again(self):
        job = self.start(tasks=ROOT / "examples/ticket", case="blocked_judge", expect=1)
        self.assertEqual(result(job, "ticket-001")["phase"], "PERSISTING")
        self.assertEqual(read(job / "status.json")["result_counts"], {})
        self.env["FIX_CASE"] = "bad"
        resumed = self.call("resume", "--job", job)
        self.assertEqual(resumed["result_counts"], {"pass": 1})
        self.assertEqual(result(job, "ticket-001")["reason"], "已确认小王")
        self.assertEqual(sum(e["kind"] == "submit" and e["role"] == "judge" for e in self.events()), 1)

    def test_standalone_without_analysis(self):
        shutil.rmtree(self.run.parent / "tianluo-eval-analysis")
        self.env["PYTHONSAFEPATH"] = "1"
        job = self.start()
        self.assertEqual(read(job / "status.json")["state"], "FINISHED")
        self.assertEqual(result(job)["verdict"], "pass")
        self.assertFalse((job / "reports").exists())

    def test_one_file_adds_help_execution_and_recovery(self):
        self.use_judge()
        self.env["FIXTURE_SECRET"] = "private-value"
        help_text = subprocess.check_output(
            [sys.executable, "-B", self.cli, "adapters", "fixture"], env=self.env, encoding="utf-8",
        )
        self.assertIn("Offline fixture", help_text)
        self.assertIn("TL_FIXTURE=1", help_text)
        self.assertNotIn("private-value", help_text)
        self.assertFalse((self.root / "events").exists())
        job = self.start(case="blocked", expect=1)
        self.env.pop("TL_FIXTURE")
        self.env["FIX_CASE"] = ""
        self.assertEqual(self.call("resume", "--job", job)["result_counts"], {"pass": 1})
        self.assertEqual(read(job / "manifest.json")["runtime_type"], "fixture")
        self.env["TL_FIXTURE"] = "1"
        self.assertEqual(self.call("rejudge", "--job", job)["result_counts"], {"pass": 1})

    def test_each_adapter_can_load_without_other_drivers(self):
        listing = subprocess.check_output([sys.executable, "-B", self.cli, "adapters"], env=self.env, encoding="utf-8")
        self.assertEqual({line.split()[0] for line in listing.splitlines()}, {*catalog(), "fixture"})
        for path in self.adapters.glob("*.py"):
            if path.stem != "__init__":
                path.unlink()
        for name, spec in catalog().items():
            source = ROOT / "skills/tianluo-eval-run/scripts/runtime/adapters" / f"{name}.py"
            with self.subTest(adapter=name):
                file = Path(shutil.copy2(source, self.adapters))
                subprocess.run([
                    sys.executable, "-B", "-c",
                    ("from importlib import import_module\nimport sys\n"
                     "driver = import_module('runtime.adapters.' + sys.argv[1])\n"
                     "assert getattr(driver, sys.argv[2]).type == sys.argv[1]"),
                    name, spec.driver,
                ], cwd=self.cli.parent, env=self.env, check=True, timeout=10)
                file.unlink()

    def test_run_ignores_packages_and_never_imports_unselected_drivers(self):
        plugin = self.adapters / "extra"
        plugin.mkdir()
        (plugin / "adapter.py").write_text('raise RuntimeError("unexpected import")', encoding="ascii")
        (self.adapters / "unfinished.py").write_text("def incomplete(", encoding="ascii")
        self.add_unused_adapter()
        job = self.start()
        self.assertEqual(result(job)["verdict"], "pass")
        self.assertFalse((job / "config.json").exists())
        self.assertFalse((job / "trials/total-001/trial-001/metrics.json").exists())

    def test_conflicting_hosts_stop_before_import(self):
        self.add_unused_adapter()
        self.env["TL_UNUSED"] = "1"
        error = self.call("start", "--tasks", self.tasks, expect=2)["error"]
        self.assertIn("歧义", error)
        self.assertIn("fixture", error)
        self.assertIn("unused", error)
        self.assertFalse((self.root / "events").exists())

    def test_catalog_rejects_invalid_declarations_without_running_them(self):
        source = (self.adapters / "fixture.py").read_text(encoding="utf-8")
        for bad in (
            source,
            source.replace('type = "fixture"', 'type = "bad"').replace('".fixture"', '"../outside"'),
            source.replace('type = "fixture"', 'type = "bad"').replace('("TL_FIXTURE=1",)', 'getenv("X")'),
        ):
            (self.adapters / "bad.py").write_text(bad, encoding="utf-8")
            self.assertIn("bad.py", self.call("adapters", expect=2)["error"])
        self.assertFalse((self.root / "events").exists())

    def test_missing_adapter_cannot_redirect_resume(self):
        job = self.start(case="blocked", expect=1)
        (self.adapters / "fixture.py").unlink()
        self.add_unused_adapter()
        self.env["TL_UNUSED"] = "1"
        self.assertIn("原运行态", self.call("resume", "--job", job, expect=2)["error"])
        self.assertEqual(self.call("status", "--job", job)["state"], "RECOVERY_REQUIRED")

    def test_driver_must_match_its_declaration(self):
        source = self.adapters / "fixture.py"
        original = source.read_text(encoding="utf-8")
        for change in ("FixtureAdapter.type = 'changed'", "FixtureAdapter.connect = None",
                       "FixtureAdapter.private_dir = '.other'"):
            source.write_text(original + "\n" + change + "\n", encoding="utf-8")
            error = self.call("start", "--tasks", self.tasks, expect=2)
            self.assertIn("适配器 fixture", error["error"])
        self.assertFalse((self.root / "events").exists())


class Contracts(unittest.TestCase):
    def test_judge_reply_is_a_single_json_object(self):
        reply = '{"verdict":"fail",\n"reward":0.99,\n"reason":"第 2 轮缺少确认"}'
        score = validate(parse_reply(reply), "full")
        self.assertEqual((score["verdict"], score["reward"], score["reason"]), ("fail", 0.99, "第 2 轮缺少确认"))
        self.assertNotIn("judge_metrics", score)
        self.assertEqual(parse_reply('{"insufficient":"对话丢失"}'), {"insufficient": "对话丢失"})
        for raw in ("", "pass 1 正确", "insufficient 对话丢失", "null", "[]", "说明 " + reply,
                    reply + "\n补充", reply + reply, "```json\n" + reply + "\n```",
                    reply.replace("0.99", '0.99,"reward":1')):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_reply(raw)

    def test_custom_metrics_require_unique_nonblank_names_and_finite_numbers(self):
        prefix = '{"verdict":"pass","reward":1,"reason":"ok","judge_metrics":'
        valid = {"次数": 0, "precision": 0.5, "change": -2, "large": 10**400}
        for metrics in (valid, {}):
            score = validate(parse_reply(prefix + json.dumps(metrics) + "}"), "full")
            self.assertEqual(score["judge_metrics"], metrics)
        for raw in (
            "null", "false", "1", "[]", '"x"', '{"":0}', '{"  ":1}', '{"x":1,"x":2}',
            '{"x":null}', '{"x":true}', '{"x":false}', '{"x":"1"}', '{"x":[0]}', '{"x":{"y":1}}',
            '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}', '{"x":1e999}', '{"x":-1e999}',
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate(parse_reply(prefix + raw + "}"), "full")
        with self.assertRaises(ValueError):
            validate({"insufficient": "无记录", "judge_metrics": {"count": 0}}, "rejudge")

    def test_strict_scores(self):
        output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = output / "reward.json"
        for raw in ["null", "false", "5", "NaN", "1e999", "-1", '"0.8"', '1,"reward":0.2']:
            path.write_text('{"verdict":"fail","reason":"x","reward":' + raw + "}", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate(read(path), "full")
        for value in ({"reward": 0, "reason": "x"}, {"reward": 0, "verdict": "fail"},
                      {"insufficient": "x", "reward": 0}, {"insufficient": ""}):
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaises(ValueError):
                validate(read(path), "rejudge")
        path.write_text('{"reward":0.99,"verdict":"fail","reason":"x"}', encoding="utf-8")
        self.assertEqual(validate(read(path), "full")["verdict"], "fail")
        path.write_text('{"insufficient":"lost"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            validate(read(path), "full")
        self.assertEqual(validate(read(path), "rejudge")["outcome"], "INSUFFICIENT_EVIDENCE")

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cli_environment import isolated_environment, temporary_project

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
        (self.asset / "task.toml").unlink()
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
            convo = read(trial / "target/conversation.json")
            self.assertEqual(convo["reply_count"], 1)
            self.assertEqual(convo["messages"][2]["text"], "小王")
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

    def test_partial_rejudge_and_immutability(self):
        parent = self.start("--repeat", "3")
        (parent / "trials/total-001/trial-001/target/response.json").unlink()
        self.analyze(parent)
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
        self.assertEqual(summary["actual_models"], {"judge": ["fixture/observed"]})
        self.assertIsNone(result(job)["reward"])
        self.assertEqual(summary_path.read_bytes(), before)
        path = job / "trials/total-001/trial-003/work/judge/input/instruction.md"
        self.assertNotIn("新题", path.read_text(encoding="utf-8-sig"))

    def test_changed_rejudge_freezes_only_changed_rules_and_resumes_once(self):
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
        rule = other / "tests/eval-skill/scripts/check.py"
        with rule.open("a", encoding="utf-8") as f:
            f.write("\n# update\n")
        partial = self.call(*args, "--tasks", self.tasks, "--judge-concurrency", "1", expect=1)
        child = Path(partial["job_dir"])
        self.assertEqual((partial["planned"], partial["parent_planned"]), (2, 4))
        self.assertFalse((child / "snapshot/tasks/total-001").exists())
        self.assertTrue((child / "snapshot/tasks/total-002/tests/eval-skill/scripts/check.py").is_file())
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
        entry = self.asset / "tests/eval-skill/SKILL.md"
        canonical = entry.read_text(encoding="utf-8-sig")
        entry.write_text(canonical, encoding="utf-8-sig", newline="\r\n")
        work = self.root / "中文 workspace"
        work.mkdir()
        self.env.update(PYTHONIOENCODING="cp936", PYTHONUTF8="0")
        job = self.start("--workspace", work)
        self.assertEqual(result(job)["cleanup_status"], "succeeded")
        self.assertEqual(result(job)["verdict"], "pass")
        trial = job / "trials/total-001/trial-001"
        self.assertEqual((trial / "target/instruction.md").read_bytes(), instruction.encode())
        self.assertEqual((trial / "work/judge/input/instruction.md").read_bytes(), instruction.encode())
        snapshot = job / "snapshot/tasks/total-001/tests/eval-skill/SKILL.md"
        self.assertEqual(snapshot.read_bytes(), entry.read_bytes())
        staged = trial / "work/judge/.fixture/skills/grade-sum/SKILL.md"
        self.assertEqual(staged.read_bytes(), canonical.encode())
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

    def test_environment_and_bad_evaluations(self):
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
        self.assertEqual(result(job)["reward"], 0.75)
        self.assertEqual(read(job / "status.json")["result_counts"], {"pass": 1})
        for case in ("unloaded", "bad", "missing", "no_script_output"):
            row = result(self.start(case=case))
            self.assertEqual(row["outcome"], "EVALUATION_ERROR")
            self.assertIsNone(row["reward"])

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
    def test_judge_single_reply(self):
        score = validate(parse_reply("fail 0.99 第 2 轮缺少确认"), "full")
        self.assertEqual((score["verdict"], score["reward"], score["reason"]), ("fail", 0.99, "第 2 轮缺少确认"))
        self.assertEqual(parse_reply("insufficient 对话丢失"), {"insufficient": "对话丢失"})
        for raw in ("", "pass 1", "insufficient", "pass NaN x", "pass 1.1 x", "pass 1 x\nfail 0 y",
                    "pass 1 x\n补充", "fail -1 x", "说明 pass 1 x", "pass 1e999 x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate(parse_reply(raw), "full")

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

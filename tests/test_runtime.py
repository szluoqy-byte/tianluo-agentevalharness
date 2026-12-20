import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cli_environment import temporary_project

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import registry
from runtime.adapters.base import AdapterSpec, Event
from runtime.adapters.opencode.adapter import OpenCodeAdapter
from runtime.core.evaluator import validate
from runtime.core.trial import Trial


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def result(job, task="total-001", index=1):
    return read(job / "trials" / task / f"trial-{index:03d}/result.json")


class Runtime(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(temporary_project())).resolve()
        self.run = self.root / "skills/tianluo-eval-run"
        self.cli = self.run / "scripts/run.py"
        self.tasks = self.root / "dataset"
        self.env = dict(os.environ)
        for name in ("TL_OPENCODE_URL", "OPENCODE", "OPENCODE_PID", "TL_CLAUDE_CODE_BIN", "CLAUDECODE",
                     "CLAUDE_CODE_SESSION_ID", "FIX_ID", "FIX_CASE"):
            self.env.pop(name, None)
        shutil.copytree(ROOT / "examples/single", self.tasks)
        shutil.copytree(ROOT / "skills/tianluo-eval-run", self.run)
        shutil.copytree(
            ROOT / "skills/tianluo-eval-analysis", self.run.parent / "tianluo-eval-analysis"
        )
        fixture = self.cli.parent / "runtime/adapters/fixture"
        fixture.mkdir()
        shutil.copy2(ROOT / "tests/fixture_adapter.py", fixture / "adapter.py")
        self.asset = self.tasks / "tasks/total-001"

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

    def start(self, *args, tasks=None, case="", background=False, expect=0):
        self.env["FIX_CASE"] = case
        params = [] if background else ["--foreground"]
        data = self.call("start", "--tasks", tasks or self.tasks, *args, *params, expect=expect)
        return Path(data["job_dir"])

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

    def test_concurrency_and_completion_barrier(self):
        large = os.environ.get("TL_LARGE_TESTS") == "1"
        count, targets, judges = (100, 10, 5) if large else (3, 2, 1)
        for i in range(2, count + 1):
            shutil.copytree(self.asset, self.tasks / "tasks" / f"total-{i:03d}")
        job = self.start("--target-concurrency", targets, "--judge-concurrency", judges)
        status = read(job / "status.json")
        self.assertEqual(status["terminal"], count)
        self.assertEqual(status["report_state"], "generated")
        self.assertEqual(read(job / "reports/summary.json")["passed"], count)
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

    def test_dialogue_limit_duplicate_and_leakage(self):
        dataset = ROOT / "examples/ticket"
        for case, replies in (("dup", 1), ("limit", 5)):
            job = self.start(tasks=dataset, case=case)
            trial = job / "trials/ticket-001/trial-001"
            conversation = read(trial / "target/conversation.json")
            self.assertEqual(conversation["reply_count"], replies)
            self.assertEqual(len(conversation["messages"]), 2 + 2 * replies)
            self.assertEqual(conversation["messages"][-1]["role"], "target")
            self.assertFalse((trial / "work/user.md").exists())
            self.assertEqual(result(job, "ticket-001")["outcome"], "COMPLETED")
        events = self.events()
        self.assertEqual(sum(e["kind"] == "open" for e in events), 6)
        first = next(e for e in events if e["kind"] == "submit")
        self.assertEqual(first["prompt"], (dataset / "tasks/ticket-001/instruction.md").read_text(encoding="utf-8-sig"))

    def test_partial_rejudge_and_immutability(self):
        parent = self.start("--repeat", "3")
        (parent / "trials/total-001/trial-001/target/response.json").unlink()
        before = (parent / "reports/summary.json").read_bytes()
        (self.asset / "instruction.md").write_text("新题不能覆盖原指令", encoding="utf-8")
        count = len(self.events())
        job = Path(
            self.call("rejudge", "--job", parent, "--tasks", self.tasks, "--foreground")["job_dir"]
        )
        opened = [e["role"] for e in self.events()[count:] if e["kind"] == "open"]
        self.assertEqual(opened, ["judge"] * 2)
        summary = read(job / "reports/summary.json")
        self.assertEqual(summary["rejudge"]["coverage"], 2 / 3)
        self.assertEqual(summary["actual_models"], {"judge": ["fixture/observed"]})
        self.assertIsNone(result(job)["reward"])
        self.assertEqual((parent / "reports/summary.json").read_bytes(), before)
        path = job / "trials/total-001/trial-003/judge/input/instruction.md"
        self.assertNotIn("新题", path.read_text(encoding="utf-8-sig"))

    def test_added_adapter_and_cross_runtime_privacy(self):
        # This Run copy includes a third adapter. Neither built-in driver is active.
        secret_names = (
            "FIX_SECRET",
            "OPENCODE_SERVER_PASSWORD",
            "OPENCODE_CONFIG_CONTENT",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN",
        )
        self.env.update(dict.fromkeys(secret_names, "not-for-scripts"))
        scripts = self.asset / "environment"
        scripts.mkdir()
        with (self.asset / "task.toml").open("a", encoding="utf-8") as config:
            config.write(
                '\n[tianluo.environment]\nprepare = "environment/prepare.py"\n'
                'cleanup = "environment/cleanup.py"\n'
            )
        check = (
            "import os\n"
            f"assert not set({secret_names!r}).intersection(os.environ)\n"
            "assert os.environ['TL_TASK_ID'] == 'total-001'\n"
        )
        (scripts / "prepare.py").write_text(
            check + "for d in ('.git', '.fixture', '.claude', '.opencode'):\n"
            "    os.makedirs('nested/' + d)\n", encoding="utf-8"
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
        self.assertEqual(read(trial / "target/instruction.json")["text"], instruction)
        self.assertEqual((trial / "judge/input/instruction.md").read_bytes(), instruction.encode())
        snapshot = job / "snapshot/tasks/total-001/tests/eval-skill/SKILL.md"
        self.assertEqual(snapshot.read_bytes(), entry.read_bytes())
        staged = trial / "judge/skills/grade-sum/SKILL.md"
        self.assertEqual(staged.read_bytes(), canonical.encode())
        self.assertEqual(result(job)["evidence_path"], "trials/total-001/trial-001/target/evidence.json")
        self.assertEqual(list((trial / "target/artifacts/nested").iterdir()), [])
        self.assertTrue((trial / "target/artifacts/answer.txt").is_file())
        manifest = read(job / "manifest.json")
        self.assertEqual(manifest["runtime_type"], "fixture")
        self.assertEqual(manifest["runtime_version"], "3.2.1")
        self.assertEqual(manifest["adapter_version"], "1")
        self.assertEqual(manifest["model_config"]["model"], "fixture/configured")
        metrics = read(trial / "metrics.json")
        self.assertEqual(metrics["token_usage"]["target"], {"input": 12, "output": 7})
        models = {"target": ["fixture/observed"], "judge": ["fixture/observed"]}
        self.assertEqual(metrics["actual_models"], models)
        self.assertEqual(read(job / "reports/summary.json")["actual_models"], models)

    def test_environment_and_bad_evaluations(self):
        scripts = self.asset / "environment"
        scripts.mkdir()
        (scripts / "prepare.py").write_text("raise SystemExit(1)", encoding="utf-8")
        (scripts / "cleanup.py").write_text("raise SystemExit(1)", encoding="utf-8")
        job = self.start()
        self.assertEqual(result(job)["outcome"], "PREPARE_ERROR")
        self.assertEqual(result(job)["cleanup_status"], "failed")
        self.assertFalse((self.root / "events").exists())
        (scripts / "prepare.py").write_text("print('prepared')", encoding="utf-8")
        job = self.start()
        self.assertEqual(result(job)["cleanup_status"], "failed")
        self.assertEqual(result(job)["reward"], 0.75)
        for case in ("unloaded", "bad", "missing"):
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

    def test_detached_cancel_no_replay(self):
        job = self.start("--repeat", "4", "--target-concurrency", "1", background=True, case="wait")
        self.wait(job, lambda s: (self.root / "events").exists())
        self.assertNotEqual(self.call("status", "--job", job)["worker_pid"], os.getpid())
        self.call("resume", "--job", job, expect=2)
        self.call("cancel", "--job", job)
        self.wait(job, lambda s: s["state"] == "CANCELLED" and s["report_state"] != "pending")
        self.assertEqual([result(job, index=i)["outcome"] for i in range(1, 5)], ["CANCELLED"] * 4)
        self.assertEqual(sum(e["kind"] == "submit" for e in self.events()), 1)

    def test_unconfirmed_stop_then_resume(self):
        job = self.start(case="blocked", expect=1)
        self.assertEqual(result(job)["cleanup_status"], "blocked")
        self.env["FIX_ID"] = "changed"
        self.call("resume", "--job", job, "--foreground", expect=2)
        self.env.pop("FIX_ID")
        self.env["FIX_CASE"] = ""
        self.call("resume", "--job", job, "--foreground")
        self.assertEqual(result(job)["outcome"], "COMPLETED")
        count = len(self.events())
        self.call("resume", "--job", job)
        self.assertEqual(len(self.events()), count)
        self.assertEqual(sum(e["kind"] == "open" for e in self.events()), 2)

    def test_standalone_without_analysis(self):
        shutil.rmtree(self.run.parent / "tianluo-eval-analysis")
        job = self.start()
        self.assertEqual(read(job / "status.json")["report_state"], "unavailable")
        self.assertEqual(result(job)["verdict"], "pass")
        self.assertFalse((job / "reports").exists())


class Contracts(unittest.IsolatedAsyncioTestCase):
    def test_registry_checks_contract_before_detection(self):
        async def invalid_poll(self):
            pass

        for overrides, error in (
            ({"type": ""}, "type"),
            ({"version": None}, "version"),
            ({"spec": None}, "AdapterSpec"),
            ({"skill_directory": None}, "skill_directory"),
            ({"find_session": None}, "find_session"),
            ({"restore_submission": None}, "restore_submission"),
            ({"poll": lambda *args: None}, "同步/异步"),
            ({"poll": invalid_poll}, "参数"),
            ({"respond": None}, "respond"),
            ({}, "重复"),
        ):
            with self.subTest(error=error), patch.object(registry, "import_module") as module:
                module.return_value.ADAPTER = type("BadAdapter", (OpenCodeAdapter,), overrides)
                with self.assertRaisesRegex(ValueError, error):
                    registry.discover()

    async def test_connection_hints_come_from_adapters(self):
        class Driver:
            spec = AdapterSpec(hint="Set MY_RUNTIME")

            @classmethod
            def detect(cls, workspace):
                return False

        with (
            patch.object(registry, "discover", return_value={"demo": Driver}),
            self.assertRaisesRegex(ValueError, "MY_RUNTIME") as error,
        ):
            await registry.bind(Path.cwd())
        self.assertNotIn("TL_OPENCODE_URL", str(error.exception))

    async def test_undeclared_native_question_is_rejected_before_sending(self):
        trial = object.__new__(Trial)
        trial.state = {"sent": {}}
        trial.adapter = type("Driver", (), {"spec": AdapterSpec(hint="text only")})()
        with self.assertRaisesRegex(ValueError, "不支持原生问答"):
            await trial.send("target", [["yes"]], Event("question", "q1"))
        self.assertNotIn("operation", trial.state)

    async def test_detect_none_or_ambiguous(self):
        class Driver:
            type = "demo"

            @classmethod
            def detect(cls, workspace):
                return True

        for matches in ({}, {"one": Driver, "two": Driver}):
            with (
                patch.object(registry, "discover", return_value=matches),
                self.assertRaises(ValueError),
            ):
                await registry.bind(Path.cwd())

    async def test_strict_scores(self):
        with tempfile.TemporaryDirectory() as path:
            output = Path(path)
            (output / "reward.json").write_text('{"reward":0,"verdict":"fail"}', encoding="utf-8")
            (output / "reward-details.json").write_text('{"reason":"missing artifact"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"reward-details\.json.*verdict"):
                validate(output, "full")
            (output / "reward-details.json").write_text('{"verdict":"fail","reason":"x"}', encoding="utf-8")
            for raw in ["null", "false", "5", "NaN", "1e999", "-1", '"0.8"', '1,"reward":0.2']:
                (output / "reward.json").write_text('{"reward":' + raw + "}", encoding="utf-8")
                with self.assertRaises(ValueError):
                    validate(output, "full")
            (output / "reward.json").write_text('{"reward":0.99}', encoding="utf-8")
            self.assertEqual(validate(output, "full")["verdict"], "fail")

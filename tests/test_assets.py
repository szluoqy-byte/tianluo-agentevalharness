"""Asset contract checks against copies of the independent skills."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
sys.path.insert(0, str(SKILLS / "tianluo-eval-run/scripts"))
from runtime.core.loader import load_tasks, snapshot_tasks


class AssetContractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.dataset = self.work / "样例 数据"
        for skill in ("review", "design"):
            shutil.copytree(SKILLS / ("tianluo-eval-" + skill), self.work / skill)
        self.creator = self.work / "design/scripts/create.py"
        self.reviewer = self.work / "review/scripts/validate.py"

    def run_cli(self, *args, stdin=None, code=0):
        result = subprocess.run(
            [sys.executable, "-I", *args],
            cwd=self.work,
            input=json.dumps(stdin, ensure_ascii=False) if stdin is not None else "",
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(code, result.returncode, result.stderr or result.stdout)
        return result.stdout

    def review(self, path, code=0):
        return json.loads(self.run_cli(self.reviewer, path, "--json", code=code))

    def assert_invalid(self, dataset=None):
        base = dataset or self.dataset
        with self.assertRaises(ValueError):
            load_tasks(base)
        result = self.review(base, code=1)
        self.assertFalse(result["ok"])
        self.assertTrue(any(i["severity"] == "error" for i in result["issues"]))

    def ticket(self):
        shutil.copytree(ROOT / "examples/ticket", self.dataset)
        return self.dataset / "tasks/ticket-001"

    def test_portable_generation_and_validation(self):
        cases = [
            {"task_id": "sum", "instruction": "  请计算 1 + 1。\n", "rubric": "仅回答 2 才通过。"},
            {
                "task_id": "owner",
                "instruction": "请确认负责人。",
                "user": "问起时告诉对方李工。",
                "rubric": "核对问答中是否确认李工。",
                "max_user_replies": 3,
            },
        ]
        self.run_cli(self.creator, "--out", self.dataset, stdin=cases)
        shutil.rmtree(self.work / "design")
        self.assertEqual(2, self.review(self.dataset)["task_count"])
        self.assertTrue(self.review(self.dataset / "tasks")["ok"])
        self.assertEqual(1, self.review(self.dataset / "tasks/sum")["task_count"])
        shutil.rmtree(self.work / "review")
        owner, total = load_tasks(self.dataset)
        self.assertEqual([owner, total], load_tasks(self.dataset / "tasks"))
        self.assertEqual(cases[0]["instruction"], (total.path / "instruction.md").read_text())
        self.assertFalse((total.path / "user.md").exists())
        self.assertNotEqual(owner.eval_name, total.eval_name)
        self.assertIn(cases[1]["rubric"], (owner.eval_skill / "SKILL.md").read_text())
        self.assertEqual(3, owner.max_user_replies)
        self.assertEqual(cases[1]["user"], (owner.path / "user.md").read_text())

    def test_generation_no_partial_write_or_overwrite(self):
        valid = {"task_id": "first", "instruction": "问题", "rubric": "判定依据"}
        for bad in (
            dict(valid, task_id="../other"),
            valid,
            dict(valid, task_id="new", user=" "),
            dict(valid, task_id="second", user="角色", max_user_replies=True),
        ):
            self.run_cli(self.creator, "--out", self.dataset, stdin=[valid, bad], code=2)
            self.assertFalse(self.dataset.exists())
        self.dataset.mkdir()
        self.run_cli(self.creator, "--out", self.dataset, stdin=[valid], code=2)
        self.assertFalse(list(self.dataset.iterdir()))

    def test_shared_references_and_snapshots(self):
        folder = self.ticket()
        shared = self.dataset / "shared"
        grading = shared / "eval-skills/ticket"
        grading.parent.mkdir(parents=True)
        (folder / "tests/eval-skill").rename(grading)
        scripts = shared / "environment/scripts"
        scripts.mkdir(parents=True)
        (scripts / "setup.py").write_text("raise AssertionError('must not execute')\n")
        (scripts / "cleanup.sh").write_text("exit 1\n")
        (folder / "task.toml").write_text(
            '[tianluo]\neval_skill="../../shared/eval-skills/ticket"\n'
            "[tianluo.environment]\ntimeout_sec=21.5\n"
            'prepare="../../shared/environment/scripts/setup.py"\n'
            'cleanup="../../shared/environment/scripts/cleanup.sh"\n'
        )
        self.assertTrue(self.review(self.dataset)["ok"])
        (original,) = load_tasks(self.dataset)
        self.assertEqual(
            (600, 300, 21.5, 5),
            (
                original.target_timeout,
                original.judge_timeout,
                original.environment_timeout,
                original.max_user_replies,
            ),
        )
        frozen = self.work / "snapshot"
        (task,) = snapshot_tasks(self.dataset / "tasks", frozen)
        self.assertEqual(frozen / "shared/eval-skills/ticket", task.eval_skill)
        self.assertEqual(frozen / "shared/environment/scripts/setup.py", task.prepare)
        self.assertEqual(frozen / "shared/environment/scripts/cleanup.sh", task.cleanup)
        self.assertEqual(original.input_hash, task.input_hash)
        self.assertEqual(original.eval_hash, task.eval_hash)
        (grading / "SKILL.md").write_text((grading / "SKILL.md").read_text() + "\n新规则")
        (updated,) = load_tasks(self.dataset)
        self.assertNotEqual(task.eval_hash, updated.eval_hash)
        self.assertEqual(task.input_hash, updated.input_hash)
        (folder / "user.md").write_text("新的用户原则")
        self.assertNotEqual(task.input_hash, load_tasks(self.dataset)[0].input_hash)
        self.assertEqual(task, load_tasks(frozen)[0])
        files = json.loads((frozen / ".tianluo-files.json").read_text())
        self.assertEqual(
            hashlib.sha256(task.cleanup.read_bytes()).hexdigest(),
            files["shared/environment/scripts/cleanup.sh"],
        )
        task.prepare.write_text("changed")
        with self.assertRaisesRegex(ValueError, "快照"):
            load_tasks(frozen)

    def test_reject_incomplete_ambiguous_or_empty_dataset(self):
        folder = self.ticket()
        bad = folder.parent / "bad"
        bad.mkdir()
        (bad / "instruction.md").write_text("只有初始指令")
        self.assert_invalid()
        shutil.rmtree(bad)
        shutil.copytree(folder, bad)
        (bad / "task.toml").write_text('[tianluo]\ntask_id="ticket-001"')
        self.assert_invalid()
        shutil.rmtree(folder)
        shutil.rmtree(bad)
        self.assert_invalid()

    def test_explicit_invalid_references_never_fall_back(self):
        folder = self.ticket()
        prepare = folder / "environment/prepare.sh"
        prepare.parent.mkdir()
        prepare.write_text("exit 0")
        self.assertEqual(prepare, load_tasks(self.dataset)[0].prepare)
        for bad in (
            '[tianluo]\neval_skill="no-such-evaluator"',
            '[tianluo.environment]\nprepare="missing.py"',
            '[tianluo.environment]\ncleanup="user.md"',
            "[tianluo]\nmax_user_replies=true",
            "[tianluo]\nmax_user_replies=0",
            "[agent]\ntimeout_sec=inf",
            "[verifier]\ntimeout_sec=-1",
            '[tianluo]\ntask_id="../outside"',
            "bad TOML",
        ):
            with self.subTest(config=bad):
                (folder / "task.toml").write_text(bad)
                self.assert_invalid()

    def test_traversal_and_nested_symlinks(self):
        folder = self.ticket()
        out = self.work / "outside"
        shutil.copytree(folder / "tests/eval-skill", out)
        for bad in (str(out), "../../../outside"):
            (folder / "task.toml").write_text(f'[tianluo]\neval_skill="{bad}"')
            self.assert_invalid()
        (folder / "task.toml").write_text("")
        link = folder / "tests/eval-skill/scripts"
        for target in (out, folder, self.work / "missing"):
            link.symlink_to(target, target_is_directory=True)
            self.assert_invalid()
            with self.assertRaises(ValueError):
                snapshot_tasks(self.dataset, self.work / "frozen")
            self.assertFalse((self.work / "frozen").exists())
            link.unlink()
        if hasattr(os, "mkfifo"):
            os.mkfifo(link)
            self.assert_invalid()
            link.unlink()
        link.symlink_to(folder / "instruction.md")
        (copied,) = snapshot_tasks(self.dataset, self.work / "frozen")
        self.assertFalse((copied.eval_skill / "scripts").is_symlink())

    def test_user_and_eval_headers(self):
        folder = self.ticket()
        for text in (b"\t \n", b"\xff"):
            (folder / "user.md").write_bytes(text)
            self.assert_invalid()
        (folder / "user.md").unlink()
        self.assertFalse(self.review(self.dataset)["tasks"][0]["user_simulation"])
        entry = folder / "tests/eval-skill/SKILL.md"
        for bad in (
            "missing header",
            "---\nname: case\n---\nbody",
            "---\nname: ../bad\ndescription: ok\n---\nbody",
        ):
            entry.write_text(bad)
            self.assert_invalid()
        entry.write_text("---\nname: grade-test\ndescription: ok\n---\n凭感觉评分")
        result = self.review(self.dataset)
        self.assertTrue(result["ok"])
        self.assertTrue(
            any(i["severity"] == "warning" and i["path"] == str(entry) for i in result["issues"])
        )

    def test_task_inventory(self):
        count = 100 if os.environ.get("TL_LARGE_TESTS") == "1" else 3
        original = self.ticket()
        for index in range(2, count + 1):
            shutil.copytree(original, original.parent / f"ticket-{index:03d}")
        self.assertEqual(count, self.review(self.dataset)["task_count"])
        tasks = snapshot_tasks(self.dataset, self.work / "snapshot")
        self.assertEqual(count, len({task.task_id for task in tasks}))

    def test_single_script_grade_repeatable(self):
        (task,) = load_tasks(ROOT / "examples/single")
        script = task.eval_skill / "scripts/check.py"
        response = self.work / "response.json"
        context = self.work / "context.json"
        for index, value in enumerate(("42", "42", "42!", None)):
            output = self.work / str(index)
            output.mkdir()
            context.write_text(
                json.dumps(
                    {"mode": "full", "response_path": str(response), "output_dir": str(output)}
                )
            )
            response.write_text(json.dumps({"text": value}))
            self.run_cli(script, context)
            self.assertEqual(
                int(index < 2), json.loads((output / "reward.json").read_text())["reward"]
            )
            self.assertEqual(
                "pass" if index < 2 else "fail",
                json.loads((output / "reward-details.json").read_text())["verdict"],
            )


if __name__ == "__main__":
    unittest.main()

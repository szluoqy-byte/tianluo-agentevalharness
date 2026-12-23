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
            [sys.executable, "-I", "-X", "utf8=0", *args],
            cwd=self.work,
            input=json.dumps(stdin, ensure_ascii=False) if stdin is not None else "",
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(code, result.returncode, result.stderr or result.stdout)
        return result.stdout

    def review(self, path, code=0):
        return json.loads(self.run_cli(self.reviewer, path, "--details", code=code))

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
        self.assertEqual(
            cases[0]["instruction"].encode(), (total.path / "instruction.md").read_bytes()
        )
        self.assertFalse((total.path / "task.toml").exists())
        self.assertEqual([total], load_tasks(total.path))
        self.assertEqual((600, 300), (total.target_timeout, total.judge_timeout))
        self.assertFalse((total.path / "user.md").exists())
        self.assertNotEqual(owner.judge_skill_name, total.judge_skill_name)
        self.assertIn(cases[1]["rubric"], (owner.judge_dir / "judge-skill/SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(3, owner.max_user_replies)
        self.assertEqual((owner.path / "task.toml").read_bytes(), b"max_user_replies = 3\n")
        self.assertEqual(cases[1]["user"], (owner.path / "user.md").read_text(encoding="utf-8"))

    def test_windows_input_files_and_exact_instruction_bytes(self):
        case = {"task_id": "工单 甲", "instruction": "第一行\r\n第二行\n", "rubric": "中文规则"}
        source = self.work / "任务 列表.json"
        for encoding in ("utf-8-sig", "utf-16"):
            dataset = self.work / encoding
            source.write_bytes(json.dumps([case], ensure_ascii=False).encode(encoding))
            self.run_cli(self.creator, "--input", source, "--out", dataset)
            self.assertTrue(self.review(dataset)["ok"])
            (item,) = load_tasks(dataset)
            self.assertEqual(item.task_id, case["task_id"])
            self.assertEqual(
                (item.path / "instruction.md").read_bytes(), case["instruction"].encode()
            )

    def test_portable_task_ids_and_device_names(self):
        case = {"task_id": "ok", "instruction": "question", "rubric": "rule"}
        folder = self.ticket()
        other = self.work / "generated"
        for name in ("NUL.txt", "aUx", "LPT².md", "com1", "abc:ads", "abc.", "abc ", "abc?"):
            with self.subTest(name=name):
                self.run_cli(self.creator, "--out", other, stdin=[dict(case, task_id=name)], code=2)
                self.assertFalse(other.exists())
        self.run_cli(self.creator, "--out", other, stdin=[case, dict(case, task_id="OK")], code=2)
        # Task identity has exactly one source, even for a copied task.
        (folder / "task.toml").write_text('task_id="other"', encoding="utf-8")
        self.assert_invalid()

    def test_only_exact_reserved_entry_routes_to_script_without_executing_it(self):
        folder = self.ticket()
        directory = folder / "tests"
        marker = self.work / "ran"
        for name in ("other.py", "Judge.py", "nested/judge.py", "judge-skill/scripts/judge.py", "judge.sh"):
            path = directory / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()", encoding="utf-8")
        self.assertEqual(load_tasks(folder)[0].grading_mode, "judge")
        self.assertEqual(self.review(folder)["tasks"][0]["grading_mode"], "judge")
        (directory / "Judge.py").unlink()
        (directory / "other.py").rename(directory / "judge.py")
        self.assertEqual(load_tasks(folder)[0].grading_mode, "script")
        details = self.review(folder)
        self.assertEqual(details["tasks"][0]["grading_mode"], "script")
        self.assertEqual(details["tasks"][0]["judge_entry"], str(directory / "judge.py"))
        self.assertTrue(details["tasks"][0]["valid"])
        self.assertEqual([issue["severity"] for issue in details["issues"]], ["warning"])
        self.assertIn("不生效", details["issues"][0]["message"])
        summary = json.loads(self.run_cli(self.reviewer, self.dataset))
        self.assertEqual((summary["script"], summary["judge"], summary["warnings"]), (1, 0, 1))
        self.assertFalse(marker.exists())
        (directory / "judge.py").unlink()
        (directory / "judge.py").mkdir()
        self.assert_invalid()

    def test_script_only_needs_instruction_and_judge_py(self):
        folder = self.dataset / "tasks/sum"
        directory = folder / "tests"
        directory.mkdir(parents=True)
        (folder / "instruction.md").write_text("1+1", encoding="utf-8")
        (directory / "judge.py").write_text("raise AssertionError('do not execute')")
        (task,) = snapshot_tasks(folder, self.work / "snapshot")
        self.assertEqual(task.grading_mode, "script")
        self.assertIsNone(task.judge_skill_name)
        self.assertEqual(task.judge_dir, task.path / "tests")
        self.assertEqual(self.review(folder)["issues"], [])
        (directory / "judge.py").rename(directory / "check.py")
        self.assert_invalid()

    def test_inactive_skill_is_not_an_input_or_a_scoring_dependency(self):
        folder = self.ticket()
        directory = folder / "tests"
        original = load_tasks(folder)[0]
        (directory / "judge.py").write_text("import helper")
        helper = directory / "helper.py"
        helper.write_text("score = 0")
        script = load_tasks(folder)[0]
        self.assertEqual(script.input_hash, original.input_hash)
        self.assertNotEqual(script.eval_hash, original.eval_hash)
        (directory / "judge-skill/SKILL.md").write_text("deliberately invalid")
        self.assertEqual(script, load_tasks(folder)[0])
        self.assertTrue(self.review(folder)["ok"])
        helper.write_text("score = 1")
        self.assertNotEqual(script.eval_hash, load_tasks(folder)[0].eval_hash)
        (directory / "judge.py").unlink()
        self.assert_invalid()

    def test_windows_script_selection_and_snapshot(self):
        folder = self.ticket()
        scripts = folder / "environment"
        scripts.mkdir()
        (scripts / "prepare.ps1").write_bytes("throw '禁止运行'\r\n".encode("utf-8-sig"))
        (scripts / "cleanup.py").write_text("raise AssertionError()", encoding="utf-8")
        (reviewed,) = self.review(self.dataset)["tasks"]
        self.assertEqual(reviewed["prepare"], str(scripts / "prepare.ps1"))
        self.assertEqual(reviewed["cleanup"], str(scripts / "cleanup.py"))
        (original,) = load_tasks(self.dataset)
        self.assertEqual(original.prepare, scripts / "prepare.ps1")
        self.assertEqual(original.cleanup, scripts / "cleanup.py")
        (scripts / "prepare.sh").touch()
        self.assert_invalid()
        config = (
            "judge_dir='.\\tests'\r\n"
            "prepare='environment\\prepare.ps1'\r\n"
        )
        (folder / "task.toml").write_bytes(config.encode("utf-8-sig"))
        for path in (folder / "instruction.md", folder / "user.md", original.judge_dir / "judge-skill/SKILL.md"):
            text = path.read_text(encoding="utf-8-sig")
            path.write_bytes(text.replace("\n", "\r\n").encode("utf-8-sig"))
        self.assertTrue(self.review(self.dataset)["ok"])
        (source,) = load_tasks(self.dataset)
        frozen = self.work / "快照"
        (copy,) = snapshot_tasks(self.dataset, frozen)
        self.assertEqual(source.input_hash, copy.input_hash)
        self.assertEqual(source.eval_hash, copy.eval_hash)
        self.assertEqual(copy.prepare.read_bytes(), original.prepare.read_bytes())
        self.assertNotIn(b"\\", (frozen / ".tianluo-files.json").read_bytes())

    def test_generation_no_partial_write_or_overwrite(self):
        valid = {"task_id": "first", "instruction": "问题", "rubric": "判定依据"}
        for bad in (
            dict(valid, task_id="../other"),
            valid,
            dict(valid, task_id="new", user=" "),
            dict(valid, task_id="new", instruction="\ufeff \n"),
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
        grading = shared / "judges/ticket"
        grading.parent.mkdir(parents=True)
        (folder / "tests").rename(grading)
        scripts = shared / "environment/scripts"
        scripts.mkdir(parents=True)
        (scripts / "setup.py").write_text(
            "raise AssertionError('must not execute')\n", encoding="utf-8"
        )
        (scripts / "cleanup.sh").write_text("exit 1\n", encoding="utf-8")
        (folder / "task.toml").write_text(
            'judge_dir="../../shared/judges/ticket"\n'
            "environment_timeout=21.5\n"
            'prepare="../../shared/environment/scripts/setup.py"\n'
            'cleanup="../../shared/environment/scripts/cleanup.sh"\n',
            encoding="utf-8",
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
        self.assertEqual(frozen / "shared/judges/ticket", task.judge_dir)
        self.assertEqual(frozen / "shared/environment/scripts/setup.py", task.prepare)
        self.assertEqual(frozen / "shared/environment/scripts/cleanup.sh", task.cleanup)
        self.assertEqual(original.input_hash, task.input_hash)
        self.assertEqual(original.eval_hash, task.eval_hash)
        entry = grading / "judge-skill/SKILL.md"
        entry.write_text(entry.read_text(encoding="utf-8") + "\n新规则", encoding="utf-8")
        (updated,) = load_tasks(self.dataset)
        self.assertNotEqual(task.eval_hash, updated.eval_hash)
        self.assertEqual(task.input_hash, updated.input_hash)
        (folder / "user.md").write_text("新的用户原则", encoding="utf-8")
        self.assertNotEqual(task.input_hash, load_tasks(self.dataset)[0].input_hash)
        self.assertEqual(task, load_tasks(frozen)[0])
        files = json.loads((frozen / ".tianluo-files.json").read_text(encoding="utf-8"))
        self.assertEqual(
            hashlib.sha256(task.cleanup.read_bytes()).hexdigest(),
            files["shared/environment/scripts/cleanup.sh"],
        )
        task.prepare.write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "快照"):
            load_tasks(frozen)

    def test_reject_incomplete_ambiguous_or_empty_dataset(self):
        folder = self.ticket()
        bad = folder.parent / "bad"
        bad.mkdir()
        (bad / "instruction.md").write_text("只有初始指令", encoding="utf-8")
        self.assert_invalid()
        shutil.rmtree(bad)
        shutil.copytree(folder, bad)
        (bad / "task.toml").write_text('task_id="ticket-001"', encoding="utf-8")
        self.assert_invalid()
        shutil.rmtree(folder)
        shutil.rmtree(bad)
        self.assert_invalid()

    def test_timeout_options_are_flat_and_independent(self):
        folder = self.ticket()
        (folder / "task.toml").write_text("target_timeout=12\njudge_timeout=3.5", encoding="utf-8")
        (entry,) = load_tasks(folder)
        self.assertEqual((entry.target_timeout, entry.judge_timeout), (12, 3.5))
        self.assertTrue(self.review(folder)["ok"])

    def test_explicit_invalid_references_never_fall_back(self):
        folder = self.ticket()
        prepare = folder / "environment/prepare.sh"
        prepare.parent.mkdir()
        prepare.write_text("exit 0", encoding="utf-8")
        self.assertEqual(prepare, load_tasks(self.dataset)[0].prepare)
        for bad in (
            'judge_dir="no-such-evaluator"',
            'judge_dir="tests/judge-skill"',
            'judge_dir="instruction.md"',
            'eval_skill="tests/judge-skill"',
            'prepare="missing.py"',
            'cleanup="user.md"',
            "max_user_replies=true",
            "max_user_replies=0",
            "target_timeout=inf",
            "[agent]\ntimeout_sec=30",
            "environment_timeout=false",
            "target_timeout=" + "1" * 400,
            "judge_timeout=-1",
            'task_id="../outside"',
            "bad TOML",
        ):
            with self.subTest(config=bad):
                (folder / "task.toml").write_text(bad, encoding="utf-8")
                self.assert_invalid()

    def test_traversal_and_windows_path_syntax(self):
        folder = self.ticket()
        out = self.work / "outside"
        shutil.copytree(folder / "tests", out)
        for bad in (
            str(out), "../../../outside", r"..\..\..\outside", r"C:\windows",
            r"C:relative", r"\root", r"\\server\share", r"\\?\C:\windows", "dir:file",
        ):
            (folder / "task.toml").write_text(f"judge_dir='{bad}'", encoding="utf-8")
            self.assert_invalid()

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_windows_junction_cannot_escape_dataset(self):
        folder = self.ticket()
        (self.work / "outside").mkdir()
        link = folder / "environment"
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", "environment", r"..\..\..\outside"],
            cwd=folder, check=True, capture_output=True,
        )
        try:
            self.assert_invalid()
        finally:
            link.rmdir()

    def test_nested_symlinks(self):
        folder = self.ticket()
        out = self.work / "outside"
        shutil.copytree(folder / "tests/judge-skill", out)
        link = folder / "tests/judge-skill/scripts"
        for target in (out, folder, self.work / "missing"):
            try:
                link.symlink_to(target, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1314:
                    self.skipTest("Windows symbolic link privilege unavailable")
                raise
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
        self.assertFalse((copied.judge_dir / "judge-skill/scripts").is_symlink())

    @unittest.skipIf(os.name == "nt", "Requires symbolic link privilege on Windows")
    def test_unsafe_task_does_not_hide_its_sibling(self):
        folder = self.ticket()
        outside = shutil.copytree(self.dataset, self.work / "outside")
        link = folder.parent / "external"
        link.symlink_to(outside, target_is_directory=True)
        self.assert_invalid(link)
        result = self.review(self.dataset, code=1)
        self.assertEqual(2, result["task_count"])
        self.assertEqual([folder.name], [t["task_id"] for t in result["tasks"] if t["valid"]])
        self.assertEqual([folder.name], [t.task_id for t in load_tasks(folder)])

    def test_user_and_eval_headers(self):
        folder = self.ticket()
        for text in (b"\t \n", b"\xff"):
            (folder / "user.md").write_bytes(text)
            self.assert_invalid()
        (folder / "user.md").unlink()
        self.assertFalse(self.review(self.dataset)["tasks"][0]["user_simulation"])
        entry = folder / "tests/judge-skill/SKILL.md"
        for bad in (
            "missing header",
            "---\nname: case\n---\nbody",
            "---\nname: ../bad\ndescription: ok\n---\nbody",
            "---\nname: con\ndescription: ok\n---\nbody",
            "\n---\nname: test\ndescription: ok\n---\nbody",
            "---\nname: 'test\ndescription: ok\n---\nbody",
        ):
            entry.write_text(bad, encoding="utf-8")
            self.assert_invalid()

    def test_review_leaves_business_judgment_to_agent(self):
        folder = self.ticket()
        self.assertFalse((folder / "task.toml").exists())
        (folder / "instruction.md").write_text("请核实负责人，不要追问地址。", encoding="utf-8")
        (folder / "tests/judge-skill/SKILL.md").write_text(
            "---\nname: grade-test\ndescription: ok\n---\n禁止凭感觉评分。",
            encoding="utf-8",
        )
        result = self.review(folder)
        self.assertEqual([], result["issues"])
        self.assertEqual(5, result["tasks"][0]["max_user_replies"])
        (frozen,) = snapshot_tasks(folder, self.work / "snapshot")
        self.assertEqual(5, frozen.max_user_replies)

    def test_dataset_inside_tasks_or_named_tasks(self):
        self.ticket()
        for path in (self.work / "tasks/my-eval", self.work / "named/tasks"):
            shutil.copytree(self.dataset, path)
            for entry in (path, path / "tasks", path / "tasks/ticket-001"):
                with self.subTest(path=entry):
                    self.assertEqual(self.review(entry)["task_count"], 1)
                    self.assertEqual([t.task_id for t in load_tasks(entry)], ["ticket-001"])

    def test_task_inventory(self):
        count = 100 if os.environ.get("TL_LARGE_TESTS") == "1" else 3
        original = self.ticket()
        for index in range(2, count + 1):
            shutil.copytree(original, original.parent / f"ticket-{index:03d}")
        self.assertEqual(count, self.review(self.dataset)["task_count"])
        tasks = snapshot_tasks(self.dataset, self.work / "snapshot")
        self.assertEqual(count, len({task.task_id for task in tasks}))

    def test_review_summary_is_bounded_but_still_checks_every_task(self):
        folder = self.ticket()
        for n in range(2, 9):
            shutil.copytree(folder, folder.parent / f"ticket-{n:03d}")
        summary = json.loads(self.run_cli(self.reviewer, self.dataset))
        self.assertEqual(summary["multi_turn"], 8)
        self.assertNotIn("tasks", summary)
        for task in folder.parent.iterdir():
            (task / "instruction.md").unlink()
        summary = json.loads(self.run_cli(self.reviewer, self.dataset, code=1))
        self.assertFalse(summary["ok"])
        self.assertEqual((summary["errors"], summary["issues_omitted"]), (8, 3))
        self.assertEqual(len(summary["issues"]), 5)
        self.assertEqual(len(self.review(self.dataset, code=1)["issues"]), 8)

    def test_single_script_grade_repeatable(self):
        (task,) = load_tasks(ROOT / "examples/single")
        script = task.judge_dir / "judge.py"
        response = self.work / "response.json"
        context = self.work / "context.json"
        for index, value in enumerate(("42", "42", "42!", None)):
            output = self.work / str(index)
            output.mkdir()
            context.write_text(
                json.dumps(
                    {"mode": "full", "response_path": str(response), "output_dir": str(output)}
                ),
                encoding="utf-8",
            )
            response.write_text(json.dumps({"text": value}), encoding="utf-8")
            self.run_cli(script, context)
            self.assertEqual(
                int(index < 2),
                json.loads((output / "reward.json").read_text(encoding="utf-8"))["reward"],
            )
            self.assertEqual(
                "pass" if index < 2 else "fail",
                json.loads((output / "reward.json").read_text(encoding="utf-8"))["verdict"],
            )

    def test_bom_and_windows_newlines_in_judge_inputs(self):
        work = self.work / "Judge 文档"
        work.mkdir()
        context = work / "eval-context.json"
        answer = work / "response.json"
        index = work / "evidence.json"
        files = {
            answer: {"text": "42"},
            index: {"ready": True, "unavailable": []},
            context: {
                "output_dir": str(work), "response_path": str(answer),
                "evidence_index_path": str(index), "artifacts_path": str(work),
            },
        }
        for path, obj in files.items():
            path.write_text(
                json.dumps(obj, ensure_ascii=False, indent=2),
                encoding="utf-16" if path == context else "utf-8-sig", newline="\r\n",
            )
        notice = "您好，订单 A102 取货时间由 14:00 改为 16:00。"
        (work / "notice.txt").write_text(notice + "\n", encoding="utf-8-sig", newline="\r\n")
        for sample, name in (("single", "judge.py"), ("hybrid", "judge-skill/scripts/extract.py")):
            sample_dir = ROOT / "examples" / sample
            (script,) = sample_dir.glob(f"tasks/*/tests/{name}")
            result = subprocess.run(
                [sys.executable, "-B", script, context], cwd=work, timeout=10,
                env={**os.environ, "PYTHONIOENCODING": "cp936"},
                capture_output=True, encoding="utf-8", check=True,
            )
            if sample == "hybrid":
                self.assertEqual(json.loads(result.stdout)["text"], notice)
        reward = json.loads((work / "reward.json").read_text(encoding="utf-8"))
        self.assertEqual(reward["reward"], 1)
        checks = json.loads((work / "notice-checks.json").read_text(encoding="utf-8"))
        self.assertTrue(all(checks["checks"].values()))


if __name__ == "__main__":
    unittest.main()

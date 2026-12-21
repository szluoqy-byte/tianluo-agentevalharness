"""Offline installation checks. No runtime, model calls or Job execution."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path("skills/tianluo-eval-run/scripts")
sys.path.insert(0, str(ROOT / SCRIPTS))
from runtime.adapters import catalog

ENTRIES = {"design": "create", "review": "validate", "run": "run", "analysis": "analyze"}


class InstallationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.source = self.home / "源 目录"
        self.cli = self.source / "examples/install.py"
        self.cli.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "examples/install.py", self.cli)
        shutil.copytree(ROOT / "skills", self.source / "skills")
        self.project = self.home / "示例 项目"
        self.project.mkdir()
        self.adapter, spec = next(iter(catalog().items()))
        self.dest = self.project / spec.install_dir / "skills"
        self.backups = self.dest.parent / "tianluo-backups"

    def invoke(self, *args, stdin="", success=True):
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-s", "-X", "utf8", *args],
            cwd=self.project,
            env={**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)},
            input=stdin,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15, check=False,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr or result.stdout)
        return result.stdout

    def install(self, *args, success=True):
        return self.invoke(self.cli, "--adapter", self.adapter, "--project", self.project, *args, success=success)

    def test_each_destination_gets_all_adapters_without_cross_imports(self):
        help_text = self.invoke(self.cli, "--help")
        for name, spec in catalog().items():
            with self.subTest(adapter=name):
                self.assertIn(name, help_text)
                project = self.project / name
                project.mkdir()
                args = (self.cli, "--adapter", name, "--project", project)
                self.invoke(*args)
                self.invoke(*args, "--check")
                dest = project / spec.install_dir / "skills"
                self.assertEqual({s.name for s in dest.iterdir()}, {"tianluo-eval-" + role for role in ENTRIES})
                self.assertFalse((project / "skill.json").exists())
                scripts = dest / "tianluo-eval-run/scripts"
                listing = self.invoke(scripts / "run.py", "adapters")
                self.assertEqual({line.split()[0] for line in listing.splitlines()}, set(catalog()))
                # Simulate removing the other drivers from this disposable copy only.
                for other in catalog().keys() - {name}:
                    (scripts / "runtime/adapters" / f"{other}.py").unlink()
                self.assertIn(spec.title, self.invoke(scripts / "run.py", "adapters", name))
                self.invoke("-c", (
                    "import importlib, sys\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "driver = importlib.import_module('runtime.adapters.' + sys.argv[2])\n"
                    "assert getattr(driver, sys.argv[3]).type == sys.argv[2]\n"
                ), scripts, name, spec.driver)

    def test_all_entries_work_after_removing_source(self):
        self.install("--check", success=False)
        self.assertFalse(list(self.project.iterdir()))
        self.install()
        self.install("--check")
        shutil.rmtree(self.source)
        scripts = {}
        for role, name in ENTRIES.items():
            directory = self.dest / f"tianluo-eval-{role}"
            header = (directory / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(f"name: {directory.name}\n", header)
            scripts[role] = directory / f"scripts/{name}.py"
            self.invoke(scripts[role], "--help")
        spec = [{"task_id": "one", "instruction": "请回答 1 + 1。", "rubric": "回答 2 通过。"}]
        self.invoke(scripts["design"], "--out", "本地 样例", stdin=json.dumps(spec))
        review = json.loads(self.invoke(scripts["review"], "本地 样例"))
        self.assertTrue(review["ok"])
        self.assertEqual(review["task_count"], 1)
        self.assertFalse((self.project / "jobs").exists())

    def test_selective_install_ignores_caches_and_leaves_identical_files_alone(self):
        args = ("--only", "run", "analysis")
        name = "tianluo-eval-run"
        cache = Path("scripts/__pycache__/stale.pyc")

        def add_cache(root):
            (root / cache).parent.mkdir(exist_ok=True)
            (root / cache).write_bytes(b"stale")
            for ignored in (".DS_Store", "Desktop.ini", "Thumbs.db"):
                (root / ignored).touch()

        add_cache(self.source / "skills" / name)
        self.install(*args)
        self.assertEqual({d.name for d in self.dest.iterdir()}, {name, "tianluo-eval-analysis"})
        self.assertFalse((self.dest / name / cache).exists())
        for ignored in (".DS_Store", "Desktop.ini", "Thumbs.db"):
            self.assertFalse((self.dest / name / ignored).exists())
        add_cache(self.dest / name)
        entry = self.dest / name / "SKILL.md"
        before = entry.stat()
        self.install(*args, "--check")
        self.install(*args)
        self.assertEqual(entry.stat().st_ino, before.st_ino)
        self.assertEqual(entry.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertFalse((self.dest / "tianluo-eval-design").exists())

    def test_update_backs_up_local_edits_and_repairs_missing_files(self):
        args = ("--only", "review")
        self.install(*args)
        name = "tianluo-eval-review"
        entry = self.dest / name / "SKILL.md"
        script = self.dest / name / "scripts/validate.py"
        original = entry.read_bytes()
        edited = original + b"\nMy local edits\n"
        entry.write_bytes(edited)
        script.unlink()
        self.install(*args, "--check", success=False)
        self.install(*args, success=False)
        self.assertEqual(entry.read_bytes(), edited)
        self.assertFalse(script.exists())
        self.install(*args, "--update")
        self.assertEqual(entry.read_bytes(), original)
        self.assertTrue(script.is_file())
        (backup,) = self.backups.glob(f"*/{name}/SKILL.md")
        self.assertEqual(backup.read_bytes(), edited)
        self.install(*args, "--check")

    def test_update_recognizes_bom_crlf_and_preserves_original_bytes(self):
        args = ("--only", "analysis")
        self.install(*args)
        skill = self.dest / "tianluo-eval-analysis"
        entry = skill / "SKILL.md"
        original = entry.read_bytes()
        entry.write_text(
            entry.read_text(encoding="utf-8") + "\n用户笔记\n", encoding="utf-8-sig", newline="\r\n"
        )
        customized = entry.read_bytes()
        self.install(*args, "--update")
        self.assertEqual(entry.read_bytes(), original)
        (backup,) = self.backups.glob(f"*/{skill.name}/SKILL.md")
        self.assertEqual(backup.read_bytes(), customized)
        self.install(*args, "--check")

    def test_conflicts_stop_install_before_other_skills_are_written(self):
        entry = self.dest / "tianluo-eval-review/SKILL.md"
        entry.parent.mkdir(parents=True)
        text = "---\nname: another-skill\n---\n"
        entry.write_text(text, encoding="utf-8")
        for options in ((), ("--update",)):
            self.install(*options, success=False)
            self.assertEqual(entry.read_text(encoding="utf-8"), text)
            self.assertEqual(list(self.dest.iterdir()), [entry.parent])

    def test_empty_project_and_damaged_source_never_write(self):
        self.invoke(self.cli, "--adapter", self.adapter, "--project", "", success=False)
        source = self.source / "skills/tianluo-eval-analysis"
        env = source / ".ENV.development"
        env.write_text("LOCAL_SETTING=example", encoding="utf-8")
        self.install(success=False)
        env.unlink()
        (source / "scripts/analyze.py").unlink()
        self.install("--update", success=False)
        self.assertFalse(list(self.project.iterdir()))

    def test_refuse_symlink_or_junction_destinations(self):
        outside = self.home / "外部"
        outside.mkdir()
        for path in (self.dest.parent, self.dest, self.dest / "tianluo-eval-review"):
            if path == self.project:
                continue
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    subprocess.run(
                        ["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(outside)],
                        check=True, capture_output=True,
                    )
                else:
                    path.symlink_to(outside, target_is_directory=True)
                self.install("--only", "review", success=False)
                self.assertEqual(path.resolve(), outside.resolve())
                self.assertFalse(list(outside.iterdir()))
                if os.name == "nt":
                    path.rmdir()
                else:
                    path.unlink()

    def test_update_leaves_other_installation_alone(self):
        for name, spec in catalog().items():
            base = self.project / spec.install_dir
            if base != self.dest.parent:
                break
        else:
            self.skipTest("requires two distinct install directories")
        args = ("--only", "review")
        self.invoke(self.cli, "--adapter", name, "--project", self.project, *args)
        entry = Path("tianluo-eval-review/SKILL.md")
        other = base / "skills" / entry
        original = other.read_bytes() + b"\nOther local edits\n"
        other.write_bytes(original)
        self.install(*args)
        current = self.dest / entry
        current.write_bytes(current.read_bytes() + b"\nLocal edits\n")
        self.install(*args, "--update")
        self.install(*args, "--check")
        self.assertEqual(other.read_bytes(), original)
        self.assertFalse((base / "tianluo-backups").exists())


class ExampleScripts(unittest.TestCase):
    def test_bom_and_windows_newlines_in_judge_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "Judge 文档"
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
            for sample, name in (("single", "check"), ("hybrid", "extract")):
                sample_dir = ROOT / "examples" / sample
                (script,) = sample_dir.glob(f"tasks/*/tests/eval-skill/scripts/{name}.py")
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

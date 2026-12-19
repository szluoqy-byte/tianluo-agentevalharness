"""Offline installation checks. No runtime, model calls or Job execution."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = {"design": "create", "review": "validate", "run": "run", "analysis": "analyze"}


class InstallationTests(unittest.TestCase):
    platform = "opencode"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.source = self.home / "源 目录"
        self.cli = self.source / f"examples/install_{self.platform}.py"
        self.cli.parent.mkdir(parents=True)
        for platform in {"opencode", self.platform}:
            shutil.copy2(ROOT / f"examples/install_{platform}.py", self.cli.parent)
        shutil.copytree(ROOT / "skills", self.source / "skills")
        self.project = self.home / "示例 项目"
        self.project.mkdir()
        self.dest = self.project / f".{self.platform}/skills"
        self.backups = self.dest.parent / "tianluo-backups"

    def invoke(self, *args, stdin="", success=True):
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-s", *args],
            cwd=self.project,
            env={"HOME": str(self.home)},
            input=stdin,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr or result.stdout)
        return result.stdout

    def install(self, *args, success=True):
        return self.invoke(self.cli, "--project", self.project, *args, success=success)

    def test_all_entries_work_after_removing_source(self):
        self.install("--check", success=False)
        self.assertFalse(list(self.project.iterdir()))
        self.install()
        self.install("--check")
        shutil.rmtree(self.source)
        scripts = {}
        for role, name in ENTRIES.items():
            directory = self.dest / f"tianluo-eval-{role}"
            self.assertIn(f"name: {directory.name}\n", (directory / "SKILL.md").read_text())
            scripts[role] = directory / f"scripts/{name}.py"
            self.invoke(scripts[role], "--help")
        spec = [{"task_id": "one", "instruction": "请回答 1 + 1。", "rubric": "回答 2 通过。"}]
        self.invoke(scripts["design"], "--out", "本地 样例", stdin=json.dumps(spec))
        review = json.loads(self.invoke(scripts["review"], "本地 样例", "--json"))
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
            (root / ".DS_Store").touch()

        add_cache(self.source / "skills" / name)
        self.install(*args)
        self.assertEqual({d.name for d in self.dest.iterdir()}, {name, "tianluo-eval-analysis"})
        self.assertFalse((self.dest / name / cache).exists())
        self.assertFalse((self.dest / name / ".DS_Store").exists())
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

    def test_conflicts_stop_install_before_other_skills_are_written(self):
        entry = self.dest / "tianluo-eval-review/SKILL.md"
        entry.parent.mkdir(parents=True)
        text = "---\nname: another-skill\n---\n"
        entry.write_text(text)
        for options in ((), ("--update",)):
            self.install(*options, success=False)
            self.assertEqual(entry.read_text(), text)
            self.assertEqual(list(self.dest.iterdir()), [entry.parent])

    def test_empty_project_and_damaged_source_never_write(self):
        self.invoke(self.cli, "--project", "", success=False)
        source = self.source / "skills/tianluo-eval-analysis"
        env = source / ".env"
        env.write_text("LOCAL_SETTING=example")
        self.install(success=False)
        env.unlink()
        (source / "scripts/analyze.py").unlink()
        self.install("--update", success=False)
        self.assertFalse(list(self.project.iterdir()))

    def test_refuse_symlink_destinations(self):
        outside = self.home / "外部"
        outside.mkdir()
        for path in (self.dest.parent, self.dest, self.dest / "tianluo-eval-review"):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(outside, target_is_directory=True)
                self.install("--only", "review", success=False)
                self.assertTrue(path.is_symlink())
                self.assertFalse(list(outside.iterdir()))
                path.unlink()


class ClaudeInstallationTests(InstallationTests):
    platform = "claude"

    def test_claude_update_leaves_opencode_installation_alone(self):
        self.assertIn("Claude Code", self.invoke(self.cli, "--help"))
        self.invoke(self.cli.parent / "install_opencode.py", "--project", self.project)
        entry = Path("skills/tianluo-eval-review/SKILL.md")
        other = self.project / ".opencode" / entry
        other.write_text(other.read_text() + "\nOpenCode customization\n")
        original = other.read_bytes()
        self.install("--only", "review")
        current = self.project / ".claude" / entry
        current.write_text(current.read_text() + "\nClaude customization\n")
        self.install("--only", "review", "--update")
        self.install("--only", "review", "--check")
        self.assertEqual(other.read_bytes(), original)
        self.assertFalse((self.project / ".opencode/tianluo-backups").exists())

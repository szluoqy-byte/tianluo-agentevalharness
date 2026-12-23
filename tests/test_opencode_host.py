"""Local CLI selection, session identity and recovery without a live model."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import bind, catalog
from runtime.adapters.opencode import OpenCodeAdapter


class HostTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)}, clear=True))

    def test_no_inference_from_files_path_or_pid(self):
        (self.root / ".opencode").mkdir()
        os.environ.update(PATH=str(Path(sys.executable).parent), OPENCODE_PID="42")
        self.assertFalse(catalog()["opencode"].matches())
        with patch("subprocess.run") as run, self.assertRaisesRegex(ValueError, "未识别"):
            bind(self.root)
        run.assert_not_called()

    def test_explicit_binary_does_not_fall_back_to_path(self):
        os.environ.update(OPENCODE="1", TL_OPENCODE_BIN=str(self.root / "missing"))
        with patch("subprocess.run") as run, self.assertRaisesRegex(ValueError, "TL_OPENCODE_BIN"):
            bind(self.root)
        run.assert_not_called()

    def test_cli_preflight_and_resume_check(self):
        os.environ.update(TL_OPENCODE_BIN=sys.executable,
                          OPENCODE_CONFIG_CONTENT='{"model":"local/test","key":"secret"}')
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "1.17.8\n")) as call:
            first = bind(self.root)
            self.assertEqual([c.args[0][1] for c in call.call_args_list], ["--version", "session"])
            self.assertNotIn("secret", str(first.configured_model))
            binding = {"runtime_type": first.type, "instance_id": first.instance_id}
            bind(self.root, binding)
            for change in ({"XDG_DATA_HOME": "different"}, {"OPENCODE_CONFIG_CONTENT": '{"model":"new"}'}):
                with patch.dict(os.environ, change), self.assertRaisesRegex(ValueError, "停止恢复"):
                    bind(self.root, binding)

    def test_session_id_is_taken_from_first_cli_turn_only(self):
        adapter = OpenCodeAdapter("opencode", "1.17.8")
        meta = {"directory": str(self.root), "count": 1, "role": "target", "id": "local"}
        command = adapter._command(meta)
        self.assertEqual(command[:4], ["opencode", "run", "--format", "json"])
        self.assertEqual(command[command.index("--dir") + 1], str(self.root))
        meta["count"] += 1
        with self.assertRaisesRegex(ValueError, "禁止另开"):
            adapter._command(meta)
        stop = {"sessionID": "ses_first", "type": "step_finish", "part": {"reason": "stop"}}
        log = self.root / "events.jsonl"
        log.write_text(json.dumps(stop), encoding="utf-8")
        self.assertEqual(adapter._result(log, meta, self.root, 0).kind, "turn_end")
        self.assertEqual(adapter._command(meta)[-2:], ["--session", "ses_first"])
        stop["sessionID"] = "ses_other"
        log.write_text(json.dumps(stop), encoding="utf-8")
        self.assertEqual(adapter._result(log, meta, self.root, 0).kind, "error")
        self.assertEqual(meta["native_id"], "ses_first")

    def test_export_retries_only_a_failed_read_once(self):
        adapter = OpenCodeAdapter("opencode", "1.17.8")
        meta = {"directory": str(self.root), "role": "judge", "native_id": "ses_exact"}
        record = {"info": {"directory": str(self.root), "id": "ses_exact"}, "messages": []}
        success = subprocess.CompletedProcess([], 0, json.dumps(record).encode())
        for failed in (subprocess.CalledProcessError(1, "export"), subprocess.TimeoutExpired("export", 20),
                       subprocess.CompletedProcess([], 0, b'{"info":')):
            with self.subTest(failed=failed), patch("subprocess.run", side_effect=[failed, success]) as call:
                adapter.export(meta, self.root)
                self.assertEqual([c.args[0] for c in call.call_args_list],
                                 [["opencode", "export", "ses_exact", "--pure"]] * 2)
                self.assertEqual(json.loads((self.root / "session.json").read_bytes())["session"], record["info"])
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "export")) as call:
            with self.assertRaisesRegex(ValueError, "已保留"):
                adapter.export(meta, self.root)
            self.assertEqual(call.call_count, 2)

    def test_foreign_export_preserves_own_cli_records(self):
        adapter = OpenCodeAdapter("opencode", "1.17.8")
        meta = {"directory": str(self.root), "role": "target", "native_id": "ses_exact"}
        dest = self.root / "session"
        turn = dest / "turn-001"
        turn.mkdir(parents=True)
        log = turn / "events.jsonl"
        log.write_text('{"sessionID":"ses_exact"}', encoding="utf-8")
        foreign = {
            "info": {"directory": str(self.root), "id": "ses_exact"},
            "messages": [{"info": {"sessionID": "ses_foreign"}}],
        }
        result = subprocess.CompletedProcess([], 0, json.dumps(foreign).encode())
        with patch("subprocess.run", return_value=result) as call, self.assertRaisesRegex(ValueError, "已保留"):
            adapter.export(meta, dest)
        self.assertEqual(call.call_count, 1)
        self.assertFalse((dest / "session.json").exists())
        self.assertEqual(json.loads(log.read_bytes()), {"sessionID": "ses_exact"})

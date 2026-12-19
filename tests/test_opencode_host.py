"""Offline host detection checks. No server or model requests."""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import registry
from runtime.adapters.opencode import host, managed
from runtime.adapters.opencode.adapter import MANAGED, OpenCodeAdapter


class HostTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.binary = self.root / "with spaces" / "opencode"
        self.binary.parent.mkdir()
        self.binary.touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"OPENCODE": "1", "OPENCODE_PID": "42"}))
        self.enterContext(patch("os.getppid", return_value=43))
        self.enterContext(patch("sys.platform", "darwin"))

    def test_mac_ancestor(self):
        def run(*command):
            if command[0] == "/bin/ps":
                self.assertEqual(command[-1], "uid=,ppid=")
                row = "42" if command[3] == "43" else "1"
                return subprocess.CompletedProcess(command, 0, f"{os.geteuid()} {row}\n", "")
            self.assertIn("42", command)
            self.assertIn("-sTCP:LISTEN", command)
            return subprocess.CompletedProcess(command, code, out, err)

        with patch.object(host, "_run", side_effect=run), patch.object(
            host, "_mac_executable", return_value=self.binary
        ):
            for addr in ("127.0.0.1:53217", "[::1]:4096"):
                code, out, err = 0, f"p42\nf4\nn{addr}\n", ""
                self.assertEqual(host.resolve_host(), (str(self.binary), f"http://{addr}"))
            code, out, err = 1, "", ""
            self.assertEqual(host.resolve_host(), (str(self.binary), None))
            for code, out, err in (
                (1, "", "lsof warning"), (0, "p99\nn127.0.0.1:4096", ""),
                (0, "p42\nn*:4096", ""), (0, "p42\nn127.0.0.1:123\nn127.0.0.1:456", ""),
            ):
                with self.assertRaises(ValueError):
                    host.resolve_host()

    def test_conflicting_native_hosts_do_not_connect(self):
        env = {"OPENCODE": "1", "OPENCODE_PID": "42", "CLAUDECODE": "1"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(host, "resolve_host") as resolve,
            self.assertRaisesRegex(ValueError, "歧义"),
        ):
            asyncio.run(registry.bind(self.root))
        resolve.assert_not_called()

    def test_tui_without_markers_only_matches_through_shell_parents(self):
        processes = {
            43: (os.geteuid(), 42, Path("/bin/zsh")),
            42: (os.geteuid(), 1, self.binary),
        }
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(host, "_process", side_effect=processes.__getitem__),
            patch.object(host, "_mac_listeners", return_value=[]) as listeners,
        ):
            self.assertTrue(OpenCodeAdapter.detect(self.root))
            self.assertEqual(host.resolve_host(), (str(self.binary), None))
            listeners.assert_called_once_with(42)
            processes[43] = (os.geteuid(), 42, Path("/usr/bin/another-host"))
            self.assertFalse(OpenCodeAdapter.detect(self.root))

    def test_worker_rebinds_without_parent_and_rejects_changed_model(self):
        env = {"TL_OPENCODE_URL": "http://127.0.0.1:52300", MANAGED: str(self.binary)}
        paths = {"directory": str(self.root), "state": "s", "config": "c", "home": "h"}
        replies = {
            "/path": paths, "/global/health": {"healthy": True, "version": "1.17.8"},
            "/config": {"model": "model-a"},
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(OpenCodeAdapter, "_get", AsyncMock(side_effect=lambda key, _: replies[key])),
            patch.object(host, "resolve_host") as resolve,
        ):
            first = asyncio.run(registry.bind(self.root))
            binding = {"runtime_type": first.type, "instance_id": first.instance_id}
            os.environ["TL_OPENCODE_URL"] = "http://127.0.0.1:52301"
            asyncio.run(registry.bind(self.root, binding))
            replies["/config"]["model"] = "model-b"
            with self.assertRaisesRegex(ValueError, "停止恢复"):
                asyncio.run(registry.bind(self.root, binding))
        resolve.assert_not_called()

    def test_invalid_or_unrelated_pid_never_reaches_listener_lookup(self):
        with patch.object(host, "_process") as process, patch.object(host, "_mac_listeners") as ls:
            for pid in ("", "0", "-1", "42;bad"):
                os.environ["OPENCODE_PID"] = pid
                with self.assertRaises(ValueError):
                    host.resolve_host()
            process.assert_not_called()
            for pid, uid, path in (
                ("42", os.geteuid(), self.binary),
                ("43", os.geteuid() + 1, self.binary),
                ("43", os.geteuid(), Path("/bin/sh")),
            ):
                os.environ["OPENCODE_PID"] = pid
                process.return_value = uid, 1, path
                with self.assertRaises(ValueError):
                    host.resolve_host()
            ls.assert_not_called()

    def test_linux_filters_other_inodes_and_non_listening_sockets(self):
        fd, net = self.root / "fd", self.root / "net"
        fd.mkdir()
        net.mkdir()
        sock = self.enterContext(socket.socket(socket.AF_UNIX))
        sock.bind(str(self.root / "test.sock"))
        (fd / "1").symlink_to(self.root / "test.sock")
        ino = (fd / "1").stat().st_ino
        (net / "tcp").write_text(
            f"header\n0: 0100007F:1000 x 0A x x x x x {ino}\n"
            f"1: 0100007F:1234 x 01 x x x x x {ino}\n"
            f"2: 00000000:1234 x 0A x x x x x {ino + 1}\n"
        )
        (net / "tcp6").write_text(
            f"header\n0: 00000000000000000000000001000000:1001 x 0A x x x x x {ino}\n"
        )
        self.assertEqual(host._linux_listeners(self.root), ["127.0.0.1:4096", "[::1]:4097"])


class ServiceLifetime(unittest.TestCase):
    def test_only_last_writer_exit_stops_private_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = root / "opencode"
            program.write_text(
                "#!" + sys.executable + "\n"
                "import os, signal, sys\n"
                "from pathlib import Path\n"
                "assert sys.argv[1:4] == ['serve','--hostname','127.0.0.1']\n"
                "assert os.environ['OPENCODE_SERVER_PASSWORD'] not in sys.argv\n"
                "def stopped(*args):\n"
                "    Path('stopped').touch()\n"
                "    sys.exit()\n"
                "signal.signal(signal.SIGTERM, stopped)\n"
                "print('opencode server listening on http://127.0.0.1:45123', flush=True)\n"
                "signal.pause()\n"
            )
            program.chmod(0o700)
            url, password, guard = managed.start(str(program), root)
            try:
                self.assertEqual(url, "http://127.0.0.1:45123")
                self.assertTrue(password)
                with subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    pass_fds=(guard.stdin.fileno(),),
                ) as worker:
                    try:
                        guard.stdin.close()
                        with self.assertRaises(subprocess.TimeoutExpired):
                            guard.wait(timeout=0.1)
                    finally:
                        worker.kill()
                self.assertEqual(guard.wait(timeout=5), 0)
                self.assertTrue((root / "stopped").exists())
            finally:
                guard.stdin.close()
                guard.wait(timeout=5)

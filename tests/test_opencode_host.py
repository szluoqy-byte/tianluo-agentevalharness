"""Offline host detection checks. No server or model requests."""

import asyncio
import os
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tianluo-eval-run/scripts"))
from runtime.adapters import registry
from runtime.adapters.opencode import host, managed, windows_host
from runtime.adapters.opencode.adapter import MANAGED, OpenCodeAdapter


class HostTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.binary = self.root / "with spaces" / "opencode"
        self.binary.parent.mkdir()
        self.binary.touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"OPENCODE": "1", "OPENCODE_PID": "42"}))
        self.enterContext(patch("os.getppid", return_value=43))
        self.enterContext(patch("os.geteuid", return_value=1000, create=True))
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
        # Simulate /proc/PID/fd socket inodes without a Unix socket or symlink privilege.
        (fd / "1").touch()
        self.enterContext(patch.object(host.stat, "S_ISSOCK", return_value=True))
        ino = (fd / "1").stat().st_ino
        (net / "tcp").write_text(
            f"header\n0: 0100007F:1000 x 0A x x x x x {ino}\n"
            f"1: 0100007F:1234 x 01 x x x x x {ino}\n"
            f"2: 00000000:1234 x 0A x x x x x {ino + 1}\n", encoding="ascii"
        )
        (net / "tcp6").write_text(
            f"header\n0: 00000000000000000000000001000000:1001 x 0A x x x x x {ino}\n",
            encoding="ascii",
        )
        self.assertEqual(host._linux_listeners(self.root), ["127.0.0.1:4096", "[::1]:4097"])

    def _windows_chain(self):
        self.enterContext(patch("sys.platform", "win32"))
        binary = self.root / "项目 tools" / "OpenCode.EXE"
        binary.parent.mkdir()
        binary.touch(mode=0o700)
        parents = {os.getpid(): 45, 45: 44, 44: 43, 43: 42, 42: 1}
        processes = {
            os.getpid(): (b"user", 100, Path("python.exe")),
            45: (b"user", 90, Path("py.exe")),
            44: (b"user", 80, Path("CMD.exe")),
            43: (b"user", 70, Path("PowerShell.exe")),
            42: (b"user", 60, binary),
        }
        self.enterContext(patch.object(windows_host, "_parents", side_effect=parents.copy))
        self.enterContext(patch.object(windows_host, "identity", side_effect=processes.__getitem__))
        return processes

    def test_windows_tui_and_explicit_pid(self):
        processes = self._windows_chain()
        binary = str(processes[42][2])
        with patch.object(windows_host, "listeners", return_value=[]) as listeners:
            with patch.dict(os.environ, {}, clear=True):
                self.assertTrue(host.detected())
                self.assertEqual(host.resolve_host(), (binary, None))
                listeners.assert_called_once_with(42)
                launcher = self.root / ".venv" / "Scripts" / "python.exe"
                processes[45] = (b"user", 90, launcher)
                with patch.object(sys, "prefix", ".venv"), patch.object(
                    sys, "executable", str(launcher)
                ):
                    self.assertTrue(host.detected())
                processes[45] = (b"user", 90, Path("py.exe"))
                processes[43] = (b"user", 70, Path("NotAShell.exe"))
                self.assertFalse(host.detected())
            listeners.return_value = ["[::1]:51234"]
            self.assertEqual(host.resolve_host(), (binary, "http://[::1]:51234"))

    def test_windows_rejects_sid_mismatch_pid_reuse_and_wrong_executable(self):
        processes = self._windows_chain()
        binary = processes[42][2]
        with patch.object(windows_host, "listeners") as listeners:
            for candidate in (
                (b"other", 60, binary),
                (b"user", 71, binary),
                (b"user", 60, self.root / "opencode.cmd"),
            ):
                processes[42] = candidate
                with self.assertRaises(ValueError):
                    host.resolve_host()
            listeners.assert_not_called()

            processes[42] = (b"user", 60, binary)

            def replaced(pid):
                processes[pid] = (b"user", 61, binary)
                return []

            listeners.side_effect = replaced
            with self.assertRaisesRegex(ValueError, "宿主发生变化"):
                host.resolve_host()

    def test_windows_listener_tables_select_only_host_and_decode_network_ports(self):
        self._windows_chain()

        def ipv4(pid, state, address):
            return struct.pack(
                "<I4sIIII", state, socket.inet_aton(address), socket.htons(50321), 0, 0, pid
            )

        ipv6 = struct.pack(
            "<16sII16sIIII", socket.inet_pton(socket.AF_INET6, "::1"), 0,
            socket.htons(45001), bytes(16), 0, 0, 2, 42,
        )
        other = ipv4(99, 2, "0.0.0.0") + ipv4(42, 5, "127.0.0.1")
        tables = {
            socket.AF_INET: struct.pack("<I", 3) + other + ipv4(42, 2, "127.0.0.1"),
            socket.AF_INET6: bytes(4),
        }
        with patch.object(windows_host, "_table", side_effect=tables.__getitem__):
            self.assertEqual(host.resolve_host()[1], "http://127.0.0.1:50321")
            tables[socket.AF_INET6] = struct.pack("<I", 1) + ipv6
            with self.assertRaisesRegex(ValueError, "多个监听"):
                host.resolve_host()
            tables[socket.AF_INET] = struct.pack("<I", 2) + other
            self.assertEqual(host.resolve_host()[1], "http://[::1]:45001")
            tables[socket.AF_INET6] = bytes(4)
            tables[socket.AF_INET] = struct.pack("<I", 1) + ipv4(42, 2, "0.0.0.0")
            with self.assertRaisesRegex(ValueError, "回环"):
                host.resolve_host()

    @unittest.skipUnless(os.name == "nt", "requires Windows native APIs")
    def test_windows_native_identity_and_own_listener(self):
        pid = os.getpid()
        sid, created, path = windows_host.identity(pid)
        self.assertTrue(sid and created and path.is_file())
        self.assertIn(pid, windows_host._parents())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            self.assertIn(f"127.0.0.1:{sock.getsockname()[1]}", windows_host.listeners(pid))


class ServiceLifetime(unittest.TestCase):
    def test_only_last_writer_exit_stops_private_service(self):
        from runtime.processes import worker_options

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = root / "模拟服务 cli.py"
            program.write_text(
                "import os, signal, sys, time\n"
                "from pathlib import Path\n"
                "assert sys.argv[1:4] == ['serve','--hostname','127.0.0.1']\n"
                "assert os.environ['OPENCODE_SERVER_PASSWORD'] not in sys.argv\n"
                "def stopped(*args):\n"
                "    Path('stopped').touch()\n"
                "    sys.exit()\n"
                "signal.signal(signal.SIGTERM, stopped)\n"
                "print('opencode server listening on http://127.0.0.1:45123', flush=True)\n"
                "time.sleep(20)\n", encoding="utf-8"
            )
            url, password, guard = managed.start([sys.executable, str(program)], root)
            try:
                self.assertEqual(url, "http://127.0.0.1:45123")
                self.assertTrue(password)
                with worker_options((guard.stdin.fileno(),)) as options:
                    worker = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(10)"], **options
                    )
                with worker:
                    try:
                        guard.stdin.close()
                        with self.assertRaises(subprocess.TimeoutExpired):
                            guard.wait(timeout=0.1)
                    finally:
                        worker.kill()
                self.assertEqual(guard.wait(timeout=10), 0)
                if os.name != "nt":  # Windows taskkill does not deliver SIGTERM.
                    self.assertTrue((root / "stopped").exists())
            finally:
                guard.stdin.close()
                guard.wait(timeout=5)

"""Synthetic sandbox checks. No course account or model key is needed."""

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from sandbox import BWRAP, OUTPUT_LIMIT, SandboxUnavailable, run_isolated


class SandboxPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_sandbox_does_not_launch_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch("sandbox.BWRAP", folder / "missing-bwrap"):
                with patch("sandbox.asyncio.create_subprocess_exec") as spawn:
                    with self.assertRaises(SandboxUnavailable):
                        await run_isolated([sys.executable, "-c", "print('unexpected')"],
                                           cwd=folder, timeout=5)
                spawn.assert_not_called()


@unittest.skipUnless(
    sys.platform == "linux" and os.geteuid() != 0 and os.access(BWRAP, os.X_OK),
    "Requires a Linux user with Bubblewrap installed",
)
class SandboxSmokeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task = parent / "task"
        self.task.mkdir()
        self.canary = parent / "outside-task.txt"
        self.canary.write_text("synthetic credential", encoding="utf-8")

    async def test_compute_read_and_create_in_task_folder_only(self):
        sample = self.task / "sample.txt"
        sample.write_text("42", encoding="utf-8")
        host_pid = os.readlink("/proc/self/ns/pid")
        host_net = os.readlink("/proc/self/ns/net")
        host_user = os.readlink("/proc/self/ns/user")
        code = f"""
import os
from pathlib import Path
import socket

assert Path.cwd() == Path({str(self.task)!r})
assert not Path({str(self.canary)!r}).exists()
assert not os.getenv('TDS_TEST_CANARY')
assert os.readlink('/proc/self/ns/pid') != {host_pid!r}
assert os.readlink('/proc/self/ns/net') != {host_net!r}
assert os.readlink('/proc/self/ns/user') != {host_user!r}
try:
    socket.create_connection(('192.0.2.1', 443), timeout=1)
except OSError:
    pass
else:
    raise AssertionError('public address unexpectedly reachable')
answer = int(Path('sample.txt').read_text(encoding='utf-8')) + 1
Path('artifact.txt').write_text(str(answer), encoding='utf-8')
print('computed', answer)
"""
        with patch.dict(os.environ, {"TDS_TEST_CANARY": "synthetic credential"}):
            result = await run_isolated([sys.executable, "-c", code], cwd=self.task, timeout=10)
        self.assertEqual(result, "exit code 0\nSTDOUT:\ncomputed 43\n")
        self.assertEqual((self.task / "artifact.txt").read_text(encoding="utf-8"), "43")

    async def test_exit_code_and_output_bounds(self):
        code = "import sys; print('x' * 100000); print('y' * 100000, file=sys.stderr); sys.exit(3)"
        result = await run_isolated([sys.executable, "-c", code], cwd=self.task, timeout=10)
        self.assertTrue(result.startswith("exit code 3\n"))
        self.assertEqual(result.count("[output truncated]"), 2)
        self.assertLess(len(result), 2 * OUTPUT_LIMIT + 128)

    async def test_timeout_stops_background_process(self):
        command = ["/usr/bin/bash", "-c", "setsid /usr/bin/bash -c 'sleep 2; touch escaped' & wait"]
        result = await run_isolated(command, cwd=self.task, timeout=1)
        self.assertEqual(result, "TIMEOUT after 1s")
        await asyncio.sleep(1.5)
        self.assertFalse((self.task / "escaped").exists())

    async def test_cancellation_while_spawning_stops_background_process(self):
        command = ["/usr/bin/bash", "-c", "(sleep 2; touch escaped) & wait"]
        launched = asyncio.Event()
        resume = asyncio.Event()
        spawn = asyncio.create_subprocess_exec

        async def delayed_spawn(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            launched.set()
            await resume.wait()
            return process

        with patch("sandbox.asyncio.create_subprocess_exec", new=delayed_spawn):
            pending = asyncio.create_task(run_isolated(command, cwd=self.task, timeout=10))
            await asyncio.wait_for(launched.wait(), timeout=5)
            pending.cancel()
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        await asyncio.sleep(2)
        self.assertFalse((self.task / "escaped").exists())

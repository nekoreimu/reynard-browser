import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "build_gecko", Path(__file__).with_name("build_gecko.py")
)
build_gecko = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_gecko)


class CheckpointTests(unittest.TestCase):
    def test_darwin_eperm_probe_after_exit(self):
        def killpg(pgid, sig):
            if sig == 0:
                raise PermissionError(1, "Operation not permitted")
        with patch.object(build_gecko.os, "killpg", side_effect=killpg, create=True), \
             patch.object(build_gecko.subprocess, "check_output", return_value=""):
            build_gecko.stop(Mock(pid=123))

    def test_process_group_members(self):
        for output, expected in [
            (" 123 S\n 456 R\n", True),
            (" 123 Z\n 456 R\n", False),
            (" 456 S\n", False),
            ("", False),
        ]:
            with self.subTest(output=output), patch.object(
                build_gecko.subprocess, "check_output", return_value=output
            ):
                self.assertEqual(build_gecko.process_group_running(123), expected)

    def test_process_listing_failure_is_not_treated_as_exit(self):
        with patch.object(
            build_gecko.subprocess, "check_output",
            side_effect=subprocess.CalledProcessError(1, "ps"),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                build_gecko.process_group_running(123)

    def test_stop_waits_for_children_after_parent_exits(self):
        build = Mock(pid=123)
        build.poll.return_value = -signal.SIGTERM
        with patch.object(build_gecko.os, "killpg", create=True) as killpg, \
             patch.object(build_gecko, "process_group_running", side_effect=[True, False]), \
             patch.object(build_gecko.time, "sleep") as sleep:
            build_gecko.stop(build)
        killpg.assert_called_once_with(123, signal.SIGTERM)
        sleep.assert_called_once_with(1)

    def test_stop_handles_group_exiting_before_term(self):
        with patch.object(
            build_gecko.os, "killpg", create=True, side_effect=ProcessLookupError
        ):
            build_gecko.stop(Mock(pid=123))

    def test_eperm_for_exited_group_before_term(self):
        with patch.object(
            build_gecko.os, "killpg", create=True, side_effect=PermissionError
        ), patch.object(build_gecko.subprocess, "check_output", return_value=""):
            build_gecko.stop(Mock(pid=123))

    def test_hung_group_fails_instead_of_saving_checkpoint(self):
        with patch.object(build_gecko.signal, "SIGKILL", 9, create=True), \
             patch.object(build_gecko.os, "killpg", create=True) as killpg, \
             patch.object(build_gecko.time, "monotonic", side_effect=[0, 121]):
            with self.assertRaises(SystemExit):
                build_gecko.stop(Mock(pid=123))
        self.assertEqual(killpg.call_args_list[-1].args, (123, 9))

    def test_permission_failure_does_not_allow_checkpoint(self):
        with patch.object(
            build_gecko.os, "killpg", create=True, side_effect=PermissionError
        ), patch.object(build_gecko.subprocess, "check_output", return_value="123 S\n"):
            with self.assertRaises(PermissionError):
                build_gecko.stop(Mock(pid=123))

    def test_timeout_records_checkpoint_only_after_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            env = {"GECKO_RESUME": "false", "GECKO_VARIANT": "standard",
                   "GECKO_FINAL_STAGE": "false", "JOB_STARTED": str(int(time.time())),
                   "GITHUB_OUTPUT": str(output)}
            build = Mock(pid=123)
            build.wait.side_effect = subprocess.TimeoutExpired("build", 1)
            def stopped(process):
                self.assertIs(process, build)
                self.assertFalse(output.exists())
            with patch.dict(os.environ, env), \
                 patch.object(build_gecko.subprocess, "Popen", return_value=build), \
                 patch.object(build_gecko, "stop", side_effect=stopped):
                self.assertEqual(build_gecko.main(), 0)
            self.assertEqual(output.read_text(), "timed_out=true\n")

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_real_process_group_shutdown(self):
        build = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(60)"], start_new_session=True)
        try:
            self.assertTrue(build_gecko.process_group_running(build.pid))
            build_gecko.stop(build)
            self.assertFalse(build_gecko.process_group_running(build.pid))
            build.wait(timeout=5)
        finally:
            if build.poll() is None:
                os.killpg(build.pid, signal.SIGKILL)
                build.wait()


if __name__ == "__main__":
    unittest.main()

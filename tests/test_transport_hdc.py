import os
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from harmony_use.errors import CommandExecutionError, DeviceNotFoundError, ValidationError
from harmony_use.transport.base import CommandResult
from harmony_use.transport.hdc import HdcCliTransport, discover_hdc, list_hdc_targets


class TransportTests(unittest.TestCase):
    def make_hdc(self):
        directory = tempfile.TemporaryDirectory()
        path = os.path.join(directory.name, "hdc")
        with open(path, "w", encoding="utf-8") as file:
            file.write("#!/bin/sh\n")
        os.chmod(path, stat.S_IRWXU)
        self.addCleanup(directory.cleanup)
        return path

    def test_target_validation(self):
        hdc = self.make_hdc()
        with mock.patch.object(
            HdcCliTransport, "list_targets", return_value=["127.0.0.1:5555"]
        ):
            with self.assertRaises(DeviceNotFoundError):
                HdcCliTransport(target="bad;target", hdc_path=hdc)

    def test_single_loopback_and_ambiguous(self):
        hdc = self.make_hdc()
        with mock.patch.object(HdcCliTransport, "list_targets", return_value=["one"]):
            self.assertEqual(HdcCliTransport(hdc_path=hdc).target, "one")
        with mock.patch.object(
            HdcCliTransport,
            "list_targets",
            return_value=["usbser", "127.0.0.1:5555"],
        ):
            self.assertEqual(HdcCliTransport(hdc_path=hdc).target, "127.0.0.1:5555")
        with mock.patch.object(
            HdcCliTransport, "list_targets", return_value=["a", "b"]
        ):
            with self.assertRaises(DeviceNotFoundError):
                HdcCliTransport(hdc_path=hdc)

    def make_transport(self):
        hdc = self.make_hdc()
        with mock.patch.object(
            HdcCliTransport, "list_targets", return_value=["127.0.0.1:5555"]
        ):
            return HdcCliTransport(hdc_path=hdc)

    def test_shell_join_injection_and_reconnect(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            if "shell" in argv:
                if len(calls) == 1:
                    return CommandResult(1, "", "Connect failed")
                return CommandResult(0, "ok", "")
            return CommandResult(0, "", "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            result = transport.shell(["sh", "-c", "echo hi; rm -rf /"], retry_on_disconnect=True)
        self.assertEqual(result.stdout, "ok")
        self.assertIn("'echo hi; rm -rf /'", calls[0][-1])
        self.assertTrue(any("tconn" in argv for argv in calls))

    def test_command_not_found_does_not_reconnect(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            return CommandResult(127, "", "/bin/sh: nosuchcmd: not found")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            with self.assertRaises(Exception):
                transport.shell(["nosuchcmd"])
        self.assertFalse(any("tconn" in argv for argv in calls))

    def test_recv_file_reconnect_and_path_validation(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            if len(calls) == 1:
                return CommandResult(1, "", "connection reset")
            return CommandResult(0, "", "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            transport.recv_file("/data/local/tmp/a", "local")
        self.assertTrue(any("tconn" in argv for argv in calls))
        self.assertEqual(len([argv for argv in calls if "recv" in argv]), 2)
        with self.assertRaises(ValidationError):
            transport.recv_file("-bad", "local")
        with self.assertRaises(ValidationError):
            transport.send_file("local", "-bad")

    def test_subprocess_stdin_devnull(self):
        hdc = self.make_hdc()
        process = mock.Mock(returncode=0, stdout="127.0.0.1:5555\n", stderr="")
        with mock.patch(
            "harmony_use.transport.hdc.subprocess.run", return_value=process
        ) as run:
            self.assertEqual(list_hdc_targets(hdc), ["127.0.0.1:5555"])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

        transport = self.make_transport()
        process = mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch(
            "harmony_use.transport.hdc.subprocess.run", return_value=process
        ) as run:
            transport.shell(["param", "get", "const.product.model"])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_discovery_explicit_and_directory(self):
        hdc = self.make_hdc()
        self.assertEqual(discover_hdc(hdc), hdc)
        self.assertEqual(discover_hdc(os.path.dirname(hdc)), hdc)



    def test_remote_sentinel_captures_nonzero_rc_and_strips_output(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            cmd = argv[-1]
            if cmd.startswith("echo hi"):
                return CommandResult(0, "hi\n\n__HARMONY_USE_RC__:0\n", "")
            if cmd.startswith("printf no_nl"):
                return CommandResult(0, "no_nl\n__HARMONY_USE_RC__:0\n", "")
            return CommandResult(
                0,
                "/bin/sh: badcmd: inaccessible or not found\n\n__HARMONY_USE_RC__:127\n",
                "",
            )

        with mock.patch.object(transport, "_run_local", side_effect=run):
            self.assertEqual(transport.shell(["echo", "hi"]).stdout, "hi\n")
            self.assertEqual(transport.shell(["printf", "no_nl"]).stdout, "no_nl")
            with self.assertRaises(CommandExecutionError) as ctx:
                transport.shell(["badcmd"])
        self.assertEqual(ctx.exception.returncode, 127)
        self.assertIn("badcmd", ctx.exception.stdout)
        self.assertNotIn("__HARMONY_USE_RC__", ctx.exception.stdout)
        self.assertFalse(any("tconn" in argv for argv in calls))

    def test_zero_rc_fail_disconnect_triggers_reconnect(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            if "shell" in argv:
                if len(calls) == 1:
                    return CommandResult(
                        0,
                        "[Fail]Not match target founded, check connect-key please\n",
                        "",
                    )
                return CommandResult(0, "ok\n\n__HARMONY_USE_RC__:0\n", "")
            return CommandResult(0, "Connect OK\n", "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            res = transport.shell(["echo", "ok"], retry_on_disconnect=True)
        self.assertEqual(res.stdout, "ok\n")
        self.assertEqual(res.returncode, 0)
        self.assertTrue(any("tconn" in argv for argv in calls))

    def test_file_transfer_zero_rc_fail_raises_and_reconnects_on_disconnect(self):
        transport = self.make_transport()
        calls = []

        def run_missing(argv, timeout=30):
            calls.append(argv)
            return CommandResult(
                0,
                "[Fail]Error opening file: no such file or directory, path:/tmp/x\n",
                "",
            )

        with mock.patch.object(transport, "_run_local", side_effect=run_missing):
            with self.assertRaises(CommandExecutionError):
                transport.recv_file("/tmp/x", "local")
        self.assertFalse(any("tconn" in argv for argv in calls))

        calls.clear()

        def run_disconnect(argv, timeout=30):
            calls.append(argv)
            if "recv" in argv and len(calls) == 1:
                return CommandResult(
                    0,
                    "[Fail]Not match target founded, check connect-key please\n",
                    "",
                )
            return CommandResult(0, "FileTransfer finish, Size:10\n", "")

        with mock.patch.object(transport, "_run_local", side_effect=run_disconnect):
            transport.recv_file("/tmp/x", "local")
        self.assertTrue(any("tconn" in argv for argv in calls))

    def test_timeout_wrapped_in_command_execution_error(self):
        transport = self.make_transport()
        with mock.patch(
            "harmony_use.transport.hdc.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["hdc", "shell", "sleep"], 1.0),
        ):
            with self.assertRaises(CommandExecutionError):
                transport.shell(["sleep", "10"], timeout=1.0)


    def test_harmony_trace_stderr_and_file_never_pollutes_stdout(self):
        import io

        transport = self.make_transport()
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"HARMONY_TRACE": "1"}, clear=False),
            mock.patch("sys.stdout", stdout_buf),
            mock.patch("sys.stderr", stderr_buf),
            mock.patch.object(
                transport,
                "_run_local",
                return_value=CommandResult(0, "ok\n\n__HARMONY_USE_RC__:0\n", ""),
            ),
        ):
            transport.shell(["echo", "ok"])
        self.assertEqual(stdout_buf.getvalue(), "")
        err = stderr_buf.getvalue()
        self.assertIn("[harmony-use trace]", err)
        self.assertIn("transport=cli", err)
        self.assertIn("op=shell", err)
        self.assertIn("rc=0", err)
        self.assertIn("elapsed_ms=", err)

        with tempfile.TemporaryDirectory() as tmp:
            trace_file = os.path.join(tmp, "trace.log")
            stderr_buf2 = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"HARMONY_TRACE": "0", "HARMONY_TRACE_FILE": trace_file},
                    clear=False,
                ),
                mock.patch("sys.stderr", stderr_buf2),
                mock.patch.object(
                    transport,
                    "_run_local",
                    return_value=CommandResult(0, "ok\n\n__HARMONY_USE_RC__:0\n", ""),
                ),
            ):
                transport.shell(["echo", "file"])
            self.assertEqual(stderr_buf2.getvalue(), "")
            with open(trace_file, encoding="utf-8") as handle:
                content = handle.read()
            self.assertIn("op=shell", content)
            self.assertNotIn("echo file", content)

    def test_harmony_trace_disabled_by_default(self):
        import io

        transport = self.make_transport()
        stderr_buf = io.StringIO()
        env = os.environ.copy()
        env.pop("HARMONY_TRACE", None)
        env.pop("HARMONY_TRACE_FILE", None)
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("sys.stderr", stderr_buf),
            mock.patch.object(
                transport,
                "_run_local",
                return_value=CommandResult(0, "ok\n\n__HARMONY_USE_RC__:0\n", ""),
            ),
        ):
            transport.shell(["echo", "silent"])
        self.assertEqual(stderr_buf.getvalue(), "")


    def test_side_effect_shell_and_send_file_do_not_retry_by_default(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            return CommandResult(1, "", "connection reset")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            with self.assertRaises(CommandExecutionError):
                transport.shell(["uinput", "-M", "-m", "10", "10"])
        self.assertEqual(len(calls), 1)
        self.assertFalse(any("tconn" in argv for argv in calls))

        calls.clear()
        with mock.patch.object(transport, "_run_local", side_effect=run):
            with self.assertRaises(CommandExecutionError):
                transport.send_file("local", "/data/local/tmp/a")
        self.assertEqual(len(calls), 1)
        self.assertFalse(any("tconn" in argv for argv in calls))

    def test_host_command_global_vs_targeted_and_fail(self):
        transport = self.make_transport()
        calls = []

        def run(argv, timeout=30):
            calls.append(argv)
            if "fport" in argv:
                return CommandResult(0, "[Empty]\n", "")
            if "install" in argv:
                return CommandResult(0, "[Fail]App install failed\n", "")
            return CommandResult(0, "ok\n", "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            res = transport.host_command(["fport", "ls"])
            self.assertEqual(res.stdout, "[Empty]\n")
            self.assertNotIn("-t", calls[-1])

            with self.assertRaises(CommandExecutionError):
                transport.host_command(["install", "app.hap"])
            self.assertIn("-t", calls[-1])


    def test_shell_batch_splits_outputs_and_exit_codes(self):
        transport = self.make_transport()
        self.assertEqual(transport.shell_batch([]), [])

        calls = []
        batch_stdout = (
            "\n__HARMONY_BATCH_SEP__:0\n"
            "model=HAD-W32\n"
            "\n__HARMONY_BATCH_RC__:0\n"
            "\n__HARMONY_BATCH_SEP__:1\n"
            "missing key\n"
            "\n__HARMONY_BATCH_RC__:2\n"
            "\n__HARMONY_BATCH_SEP__:2\n"
            "window_ok\n"
            "\n__HARMONY_BATCH_RC__:0\n"
            "\n__HARMONY_USE_RC__:0\n"
        )

        def run(argv, timeout=30):
            calls.append(argv)
            return CommandResult(0, batch_stdout, "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            results = transport.shell_batch(
                ["param get const.product.model", "bad_cmd", "echo window_ok"]
            )

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 3)
        self.assertEqual((results[0].returncode, results[0].stdout), (0, "model=HAD-W32\n"))
        self.assertEqual((results[1].returncode, results[1].stdout), (2, "missing key\n"))
        self.assertEqual((results[2].returncode, results[2].stdout), (0, "window_ok\n"))

    def test_shell_batch_reconnect_only_when_opted_in(self):
        transport = self.make_transport()
        calls = []
        batch_stdout = (
            "\n__HARMONY_BATCH_SEP__:0\n"
            "recovered\n"
            "\n__HARMONY_BATCH_RC__:0\n"
            "\n__HARMONY_USE_RC__:0\n"
        )

        def run(argv, timeout=30):
            calls.append(argv)
            if "shell" in argv and len([c for c in calls if "shell" in c]) == 1:
                return CommandResult(1, "", "Connect failed")
            if "shell" in argv:
                return CommandResult(0, batch_stdout, "")
            return CommandResult(0, "", "")

        with mock.patch.object(transport, "_run_local", side_effect=run):
            res = transport.shell_batch(["echo ok"], retry_on_disconnect=True)
        self.assertEqual(res[0].stdout, "recovered\n")
        self.assertTrue(any("tconn" in argv for argv in calls))


if __name__ == "__main__":
    unittest.main()

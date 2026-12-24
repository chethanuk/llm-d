"""Multi-tenant stress/benchmark scripts must not report success when every kubectl/gcloud call fails."""

import contextlib
import importlib.util
import io
import itertools
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "guides/batch-serving/asynchronous-processing/multitenant/scripts"

# name, argv, success line that must only appear when the work actually succeeded
BENCHMARK = ("benchmark-heavy-redis.py", ["--prom-url", "http://prom.invalid", "--timeout", "0"], "successfully enqueued")
STRESS = [
    ("stress-test-redis.py", ["--duration", "0", "--igw-port", "1"], "finished successfully"),
    ("stress-test-pubsub.py", ["--duration", "0", "--igw-port", "1"], "finished successfully"),
]


def load(name):
    with mock.patch.dict(os.environ, {"PROJECT_ID": "test-project"}):
        spec = importlib.util.spec_from_file_location(name.replace("-", "_").removesuffix(".py"), SCRIPTS / name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


# kubectl that accepts every call and reports all 600 benchmark results as done
DRAINED = 'case "$*" in *LLEN*) echo 600 ;; *ZCARD*) echo 0 ;; esac'
# kubectl that cannot clear results-list, which still holds 600 results from an earlier run
STALE = 'case "$*" in *DEL*) exit 1 ;; *LLEN*) echo 600 ;; *ZCARD*) echo 0 ;; esac'
# kubectl/gcloud that fail only for the team-batch queue or topic, after the other teams succeeded
BATCH_FAILS = 'case "$*" in *team-batch*) exit 1 ;; esac'


def run_main(name, argv, stub):
    """Run main() with kubectl/gcloud stubs running `stub`; return (exit status, output)."""
    module = load(name)
    out = io.StringIO()
    with tempfile.TemporaryDirectory() as directory:
        for tool in ("kubectl", "gcloud"):
            fake = Path(directory) / tool
            fake.write_text(f"#!/bin/sh\n{stub}\n")
            fake.chmod(0o755)
        env = {"PATH": f"{directory}:{os.environ['PATH']}"}
        with contextlib.ExitStack() as stack, mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["x", *argv]), \
                mock.patch.object(module.time, "sleep"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if hasattr(module, "start_port_forward"):
                stack.enter_context(mock.patch.object(module, "start_port_forward", return_value=None))
            try:
                module.main()
                status = 0
            except SystemExit as e:
                status = e.code if isinstance(e.code, int) or e.code is None else 1
                status = status or 0
    return status, out.getvalue()


class MultitenantStressScriptsTest(unittest.TestCase):
    def test_failing_cluster_calls_do_not_report_success(self):
        for (name, argv, claim), stub in itertools.product([BENCHMARK, *STRESS], ["exit 1", BATCH_FAILS]):
            with self.subTest(script=name, stub=stub):
                status, output = run_main(name, argv, stub=stub)
                self.assertNotEqual(status, 0, output)
                self.assertNotIn(claim, output)

    def test_working_cluster_calls_still_report_success(self):
        for name, argv, claim in STRESS:
            with self.subTest(script=name):
                status, output = run_main(name, argv, stub="exit 0")
                self.assertEqual(status, 0, output)
                self.assertIn(claim, output)

    def test_benchmark_exit_status_follows_drain(self):
        name, _, _ = BENCHMARK
        for stub, drained in (("exit 0", False), (DRAINED, True)):
            with self.subTest(drained=drained):
                argv = ["--prom-url", "http://prom.invalid", "--timeout", "1"]
                status, output = run_main(name, argv, stub=stub)
                self.assertEqual(status, 0 if drained else 1, output)
                self.assertEqual("SUCCESS" in output, drained, output)
                self.assertEqual("Reached max wait time" in output, not drained, output)

    def test_benchmark_fails_when_previous_results_are_not_cleared(self):
        name, _, _ = BENCHMARK
        status, output = run_main(name, ["--prom-url", "http://prom.invalid", "--timeout", "1"], stub=STALE)
        self.assertNotEqual(status, 0, output)
        self.assertNotIn("SUCCESS", output, output)
        self.assertNotIn("Enqueued", output, output)

    def test_background_load_with_nothing_listening_completes_zero(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        for name, _, _ in STRESS:
            with self.subTest(script=name):
                module = load(name)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    module.send_background_load(f"http://127.0.0.1:{port}", "m", duration_sec=1)
                self.assertIn("Completed 0 completions", out.getvalue())


if __name__ == "__main__":
    unittest.main()

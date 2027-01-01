"""Check publishing failures and stale Redis results in the multi-tenant scripts."""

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


# Fail only the team-batch queue or topic after the other teams succeeded.
BATCH_FAILS = 'case "$*" in *team-batch*) exit 1 ;; esac'


def redis_replies(del_reply, zadd_reply='shift 2; echo "$(($# / 2))"'):
    """Return replies for a drained benchmark, with a configurable DEL outcome."""
    return f"""
while [ "$#" -gt 0 ] && [ "$1" != redis-cli ]; do shift; done
[ "$#" -gt 0 ] || exit 0
shift
case "$1" in
    DEL) {del_reply} ;;
    ZADD) {zadd_reply} ;;
    LLEN) echo 600 ;;
    ZCARD) echo 0 ;;
esac
"""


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
        for (name, argv, claim), stub in itertools.product(STRESS, ["exit 1", BATCH_FAILS]):
            with self.subTest(script=name, stub=stub):
                status, output = run_main(name, argv, stub=stub)
                self.assertNotEqual(status, 0, output)
                self.assertNotIn(claim, output)

    def test_working_cluster_calls_still_report_success(self):
        for name, argv, claim in STRESS:
            with self.subTest(script=name):
                status, output = run_main(name, argv, stub=redis_replies("echo 0"))
                self.assertEqual(status, 0, output)
                self.assertIn(claim, output)

    def test_redis_publish_requires_every_member_to_be_added(self):
        for (name, argv, claim), reply in itertools.product(
            [STRESS[0], BENCHMARK], ["echo READONLY", "echo 1", "exit 1"]
        ):
            with self.subTest(script=name, reply=reply):
                status, output = run_main(name, argv, redis_replies("echo 0", reply))
                self.assertNotEqual(status, 0, output)
                self.assertNotIn(claim, output)

    def test_positive_duration_requires_a_successful_gateway_request(self):
        with socket.socket() as blocked:
            blocked.bind(("127.0.0.1", 0))
            argv = ["--duration", "1", "--igw-port", str(blocked.getsockname()[1])]
            for name, _, claim in STRESS:
                with self.subTest(script=name):
                    status, output = run_main(name, argv, redis_replies("echo 0"))
                    self.assertNotEqual(status, 0, output)
                    self.assertNotIn(claim, output)

    def test_benchmark_starts_after_clearing_results(self):
        name, _, _ = BENCHMARK
        argv = ["--prom-url", "http://prom.invalid", "--timeout", "1"]
        for deleted in (0, 1):
            with self.subTest(deleted=deleted):
                status, output = run_main(name, argv, stub=redis_replies(f"echo {deleted}"))
                self.assertEqual(status, 0, output)
                self.assertIn("SUCCESS", output)

    def test_benchmark_fails_when_previous_results_are_not_cleared(self):
        name, _, _ = BENCHMARK
        argv = ["--prom-url", "http://prom.invalid", "--timeout", "1"]
        for reply in ("exit 1", "echo 'NOPERM this user has no permissions to run the del command'"):
            with self.subTest(reply=reply):
                status, output = run_main(name, argv, stub=redis_replies(reply))
                self.assertNotEqual(status, 0, output)
                self.assertNotIn("SUCCESS", output)
                self.assertNotIn("Enqueued", output)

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

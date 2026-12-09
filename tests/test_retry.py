import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, mock_open

import retry


def response(status, stdout="", stderr=""):
    return subprocess.CompletedProcess([], status, stdout, stderr)


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            region="ap-mumbai-1", config_file=Path("config"),
            compartment="ocid1.tenancy.test", availability_domain="TEST-AD",
            subnet="ocid1.subnet.test", image="ocid1.image.test",
            ssh_public_key=Path("target.pub"), attempts=3, interval=300,
        )
        self.empty = response(0, '{"data":[]}')
        self.capacity = response(1, stderr="ServiceError: Out of host capacity")
        self.accepted = response(0, '{"data":{"id":"ocid1.instance.test"}}')

    def check_retry(self, results, exit_status, calls, sleeps):
        with (
            patch.object(retry, "call_oci", side_effect=results) as oci,
            patch.object(retry.time, "sleep") as sleep,
            patch.object(retry, "log"),
        ):
            self.assertEqual(retry.retry_launch("oci", self.args), exit_status)
            self.assertEqual(oci.call_count, calls)
            self.assertEqual(sleep.call_count, sleeps)
            if calls > 1:
                launch = oci.call_args_list[1].args[0]
                self.assertIn("--no-retry", launch)
                self.assertIn("--ssh-authorized-keys-file", launch)

    def test_launch_success(self):
        self.check_retry([self.empty, self.accepted], 0, 2, 0)

    def test_capacity_then_success(self):
        self.check_retry([self.empty, self.capacity, self.accepted], 0, 3, 1)

    def test_capacity_exhausted(self):
        self.check_retry([self.empty, self.capacity, self.capacity, self.capacity], 2, 4, 2)

    def test_other_error_stops(self):
        self.check_retry([self.empty, response(1, stderr="Unauthorized")], 1, 2, 0)

    def test_existing_instance_prevents_launch(self):
        self.check_retry([response(0, '{"data":[{"lifecycle-state":"PROVISIONING"}]}')], 0, 1, 0)

    def test_terminated_instance_can_be_replaced(self):
        terminated = response(0, '{"data":[{"lifecycle-state":"TERMINATED"}]}')
        self.check_retry([terminated, self.accepted], 0, 2, 0)

    def test_failed_lookup_prevents_launch(self):
        self.check_retry([response(1, stderr="Unauthorized")], 1, 1, 0)

    def test_ambiguous_launch_stops(self):
        self.check_retry([self.empty, response(0, '{"data":{"id":"bad-id"}}')], 1, 2, 0)

    def test_background_detaches_and_redirects(self):
        with (
            patch.object(sys, "argv", ["retry.py", "--background", "--region", "ap-mumbai-1"]),
            patch.object(Path, "open", mock_open()),
            patch.object(subprocess, "Popen") as process,
            patch.object(retry, "log"),
        ):
            retry.detach(Path("oci_retry.log"))
            self.assertNotIn("--background", process.call_args.args[0])
            self.assertTrue(process.call_args.kwargs["start_new_session"])
            self.assertEqual(process.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(process.call_args.kwargs["stderr"], subprocess.STDOUT)

    def test_duplicate_process_lock(self):
        from unittest.mock import Mock

        fcntl = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=Mock(side_effect=BlockingIOError))
        self.args.background = False
        with (
            patch.dict(sys.modules, {"fcntl": fcntl}),
            patch.object(retry, "parse_args", return_value=self.args),
            patch.object(retry, "log"),
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "open", mock_open()),
            patch.object(retry.shutil, "which", return_value="oci"),
            patch.object(retry, "retry_launch") as launch,
        ):
            self.assertEqual(retry.main(), 1)
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()

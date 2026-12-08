import copy
import os
import unittest
from unittest.mock import patch
from retry import Stop, validate, capacity_only

def fixture():
    return {"complete": True, "resource_changes": [{
        "type": "oci_core_instance", "mode": "managed", "change": {
            "actions": ["create"], "after": {
                "shape": "VM.Standard.A1.Flex",
                "shape_config": [{"ocpus": 2, "memory_in_gbs": 12}],
                "source_details": [{"source_type": "image", "source_id": "test-image",
                                    "boot_volume_size_in_gbs": 50}],
            }, "after_unknown": {},
        }
    }]}

class PlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = fixture()
        self.change = self.plan["resource_changes"][0]["change"]

    def test_allowed_plan(self):
        self.assertEqual(validate(self.plan)["shape"], "VM.Standard.A1.Flex")

    def test_no_changes(self):
        self.change["actions"] = ["no-op"]
        self.assertIsNone(validate(self.plan))

    def test_replacement_not_allowed(self):
        self.change["actions"] = ["delete", "create"]
        with self.assertRaises(Stop):
            validate(self.plan)

    def test_additional_vm_or_network_not_allowed(self):
        for kind in ["oci_core_instance", "oci_core_vcn"]:
            with self.subTest(kind=kind):
                plan = copy.deepcopy(self.plan)
                plan["resource_changes"].append({"type": kind, "mode": "managed", "change": {"actions": ["create"]}})
                with self.assertRaises(Stop):
                    validate(plan)

    def test_reject_intel_or_oversized_a1(self):
        self.change["after"]["shape"] = "VM.Standard3.Flex"
        with self.assertRaises(Stop):
            validate(self.plan)
        self.change["after"]["shape"] = "VM.Standard.A1.Flex"
        self.change["after"]["shape_config"][0]["ocpus"] = 4
        with self.assertRaises(Stop):
            validate(self.plan)

    def test_reject_large_or_fast_boot_disk(self):
        src = self.change["after"]["source_details"][0]
        src["boot_volume_size_in_gbs"] = 100
        with self.assertRaises(Stop):
            validate(self.plan)
        src["boot_volume_size_in_gbs"] = 50
        src["boot_volume_vpus_per_gb"] = 20
        with self.assertRaises(Stop):
            validate(self.plan)

    def test_computed_default_needs_explicit_review(self):
        self.change["after"]["source_details"][0].pop("boot_volume_size_in_gbs")
        self.change["after_unknown"]["source_details"] = [{"boot_volume_size_in_gbs": True}]
        with self.assertRaises(Stop):
            validate(self.plan)
        with patch.dict(os.environ, {"CONFIRM_IMAGE_DEFAULT_BOOT": "yes"}):
            self.assertIsNotNone(validate(self.plan))

    def test_out_of_capacity_only(self):
        self.assertTrue(capacity_only("Error: 500-InternalError, Out of host capacity."))
        self.assertTrue(capacity_only("Error: Out of capacity for VM.Standard.A1.Flex."))
        self.assertFalse(capacity_only("Error: InvalidParameter"))
        self.assertFalse(capacity_only("Error: Out of host capacity\nError: Permission denied"))

class FakeClient:
    def __init__(self, apply_status="SUCCEEDED"):
        self.apply_status = apply_status
        self.applies = []

    def data(self, cmd, *args):
        if cmd == "list":
            return []
        if cmd == "create-plan-job":
            return {"id": "plan-id"}
        if cmd == "create-apply-job":
            self.applies.append(args)
            return {"id": "apply-id"}
        if cmd == "get":
            return {"lifecycle-state": "SUCCEEDED" if args[-1] == "plan-id" else self.apply_status}
        raise AssertionError(cmd)

    def file(self, cmd, *_):
        if cmd == "get-job-tf-plan":
            return fixture()
        if cmd == "get-job-tf-state":
            return {"resources": [{"mode": "managed", "type": "oci_core_instance",
                                   "instances": [{"attributes": {"id": "vm-id"}}]}]}
        raise AssertionError(cmd)

    def job(self, cmd, *_):
        assert cmd == "get-job-logs-content"
        return "Error: Out of host capacity"

    def run(self, *args):
        assert args == ("compute", "instance", "get", "--instance-id", "vm-id")
        return '{"data": {"lifecycle-state": "RUNNING"}}'


class FlowTests(unittest.TestCase):
    def test_dry_run_never_applies(self):
        import time
        from retry import attempt
        client = FakeClient()
        self.assertEqual(attempt(client, "stack", {}, None, time.time() + 10, True), "plan_ok")
        self.assertEqual(client.applies, [])

    def test_live_uses_reviewed_plan_and_verifies_running(self):
        import tempfile
        import time
        from pathlib import Path
        from retry import attempt
        client = FakeClient()
        with tempfile.TemporaryDirectory() as directory:
            state = {}
            self.assertEqual(attempt(client, "stack", state, Path(directory) / "state.json",
                                     time.time() + 10, False), "running")
            self.assertTrue(state["apply_completed"])
        self.assertEqual(len(client.applies), 1)
        self.assertIn("plan-id", client.applies[0])

    def test_only_capacity_returns_retry(self):
        import tempfile
        import time
        from pathlib import Path
        from retry import attempt
        client = FakeClient("FAILED")
        with tempfile.TemporaryDirectory() as directory:
            state = {}
            self.assertEqual(attempt(client, "stack", state, Path(directory) / "state.json",
                                     time.time() + 10, False), "capacity")
            self.assertFalse(state["apply_in_flight"])


if __name__ == "__main__":
    unittest.main()

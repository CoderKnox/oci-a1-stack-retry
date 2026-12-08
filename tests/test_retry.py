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

if __name__ == "__main__":
    unittest.main()

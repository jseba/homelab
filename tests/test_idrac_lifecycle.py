"""Synthetic reconciliation lifecycle tests; no iDRAC or network access."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/collections"))
from ansible_collections.kosmos.idrac.plugins.module_utils import lifecycle
from ansible_collections.kosmos.idrac.plugins.module_utils.device import SettingsDevice
from ansible_collections.kosmos.idrac.plugins.module_utils.redfish import DeviceError


DESIRED = {"HttpDev1EnDis": "Enabled"}
JID = "JID_123"


def job(state="Scheduled", job_id=JID, **extra):
    return {"Id": job_id, "JobType": "BIOSConfiguration", "JobState": state,
            "PercentComplete": 100 if state == "Completed" else 0,
            "Status": {"Health": "OK"}, **extra}


def snapshot():
    return {
        "system": {"PowerState": "On", "Boot": {
            "BootOrder": ["Boot0001", "Boot0002"], "BootSourceOverrideMode": "UEFI",
            "BootSourceOverrideEnabled": "Disabled", "BootSourceOverrideTarget": "None"},
            "Actions": {"#ComputerSystem.Reset": {"ResetType@Redfish.AllowableValues":
                                                     ["GracefulRestart", "ForceRestart"]}}},
        "bios": {"AttributeRegistry": "BiosAttributeRegistry.v1_0_0", "Attributes": {
            "BootMode": "Uefi", "HttpDev1EnDis": "Disabled"}},
        "pending_bios": {}, "sources": {"Attributes": {"UefiBootSeq": [
            {"Name": "NIC.HttpDevice.1-1", "Id": "BIOS#NIC.HttpDevice.1-1#http", "Index": 0, "Enabled": True},
            {"Name": "RAID.Integrated.1-1", "Id": "BIOS#RAID.Integrated.1-1#disk", "Index": 1, "Enabled": True}]}},
        "pending_sources": {"Attributes": {}}, "pending_system": {"Boot": {}},
        "jobs": [], "options": [
            {"Id": "Boot0001", "BootOptionReference": "Boot0001",
             "DisplayName": "HTTP Device 1: Integrated NIC 1", "UefiDevicePath": "VenHw(http)",
             "RelatedItem": [{"@odata.id": "/redfish/v1/Chassis/System.Embedded.1/NetworkAdapters/"
                                           "NIC.Integrated.1/NetworkDeviceFunctions/NIC.Integrated.1-1-1"}]},
            {"Id": "Boot0002", "BootOptionReference": "Boot0002",
             "DisplayName": "Generic RAID HDD", "UefiDevicePath": "VenHw(raid)"}],
        "interface": {},
    }


class FakeDevice:
    nic = "NIC.Integrated.1-1-1"

    def __init__(self, state=None):
        self.state = copy.deepcopy(state or snapshot())
        self.writes = []
        self.stage_id = JID
        self.ready_job = job()
        self.completed_job = job("Completed")
        self.task = {"Id": JID, "TaskState": "Starting", "TaskStatus": "OK", "PercentComplete": 0}
        self.after_stage = None
        self.after_reset = None
        self.after_delete = None
        self.reset_done = False

    def observe(self):
        return copy.deepcopy(self.state)

    def bios_registry(self, *args):
        return {"Id": "BiosAttributeRegistry.v1_0_0", "RegistryEntries": {"Attributes": [
            {"AttributeName": "HttpDev1EnDis", "ReadOnly": False}]}}

    def read_system(self):
        return copy.deepcopy(self.state["system"])

    def get_job(self, job_id, missing_ok=False):
        if missing_ok and ("delete_job", job_id) in self.writes:
            return None
        return copy.deepcopy(self.completed_job if self.reset_done else self.ready_job)

    def get_task(self, job_id):
        if self.reset_done:
            return {"Id": job_id, "TaskState": "Completed", "TaskStatus": "OK", "PercentComplete": 100}
        return copy.deepcopy(self.task)

    def arm_http(self, *args):
        self.writes.append(("arm_http", *args))
        self.state["system"]["Boot"].update(BootSourceOverrideEnabled="Once", BootSourceOverrideTarget="UefiHttp")
        return True

    def stage_bios(self, attributes):
        self.writes.append(("stage_bios", copy.deepcopy(attributes)))
        if self.after_stage is not None:
            self.state = copy.deepcopy(self.after_stage)
        return self.stage_id

    def stage_order(self, order):
        self.writes.append(("stage_order", copy.deepcopy(order)))
        if self.after_stage is not None:
            self.state = copy.deepcopy(self.after_stage)
        return self.stage_id

    def delete_job(self, job_id):
        self.writes.append(("delete_job", job_id))
        if self.after_delete is not None:
            self.state = copy.deepcopy(self.after_delete)

    def reset(self, reset_type):
        self.writes.append(("reset", reset_type))
        self.reset_done = True
        if self.after_reset is not None:
            self.state = copy.deepcopy(self.after_reset)


class SettingsDeviceIdentityTests(unittest.TestCase):
    def device(self, model):
        return SettingsDevice("192.0.2.1", "password", "TAG123", "uuid", "NIC.1", "aa:bb",
                              model=model)

    def test_dell_generic_bios_metadata_still_requires_exact_registry_payload(self):
        root = "/redfish/v1/Registries"
        generic_id = "BiosAttributeRegistry.v1_0_0"
        metadata_uri = f"{root}/{generic_id}"
        canonical_uri = "/redfish/v1/Systems/System.Embedded.1/Bios/BiosRegistry"
        active_id = "BiosAttributeRegistry.v1_0_3"
        bios = {"AttributeRegistry": active_id}
        for uri, payload_id, accepted in (
            (canonical_uri, active_id, True),
            (canonical_uri, generic_id, False),
            (f"{root}/other", active_id, False),
        ):
            with self.subTest(uri=uri, payload_id=payload_id):
                payload = {"Id": payload_id, "RegistryEntries": {"Attributes": [
                    {"AttributeName": "HddPlaceholder", "ReadOnly": False}]}}
                responses = {
                    root: {"Members": [{"@odata.id": metadata_uri}]},
                    metadata_uri: {"Id": generic_id, "Registry": "BiosAttributeRegistry1.0",
                                   "Location": [{"Language": "en", "Uri": uri}]},
                    uri: payload,
                }
                device = self.device("R740XD")
                with patch.object(device, "get", side_effect=responses.__getitem__):
                    if accepted:
                        self.assertEqual(device.bios_registry(bios), payload)
                    else:
                        with self.assertRaises(DeviceError):
                            device.bios_registry(bios)

    def system(self, model):
        return {"SKU": "TAG123", "Manufacturer": "Dell Inc.", "Model": model, "UUID": "uuid",
                "PowerState": "On", "Boot": {"BootSourceOverrideMode": "UEFI"}}

    def test_expected_model_matches_only_its_host(self):
        for expected, actual, accepted in (
            ("R640", "PowerEdge R640", True),
            ("R640", "poweredge r640", False),
            ("R640", "PowerEdge R740xd", False),
            ("R740XD", "PowerEdge R740xd", True),
            ("R740XD", "POWEREDGE R740XD", True),
            ("R740XD", "PowerEdge R740xd extra", False),
            ("R740XD", "PowerEdge R640", False),
        ):
            with self.subTest(expected=expected, actual=actual):
                device = self.device(expected)
                if accepted:
                    self.assertEqual(device._identity(self.system(actual))["Model"], actual)
                else:
                    with self.assertRaises(DeviceError):
                        device._identity(self.system(actual))

    def test_r740xd_cannot_arm_http(self):
        device = self.device("R740XD")
        with patch.object(device, "request") as request:
            with self.assertRaises(DeviceError):
                device.arm_http()
            request.assert_not_called()


class LifecycleTests(unittest.TestCase):
    def run_bios(self, device, **kwargs):
        return lifecycle.reconcile(device, stage="bios", desired=DESIRED, **kwargs)

    def test_inspect_check_and_converged_apply_never_write(self):
        for args in ({}, {"apply": True, "check_mode": True, "allow_reboot": True}):
            with self.subTest(args=args):
                device = FakeDevice()
                result = self.run_bios(device, **args)
                self.assertFalse(result["converged"])
                self.assertEqual(result["diff"], DESIRED)
                self.assertEqual(device.writes, [])
        device = FakeDevice()
        device.state["bios"]["Attributes"].update(DESIRED)
        result = self.run_bios(device, apply=True, allow_reboot=True)
        self.assertTrue(result["converged"])
        self.assertFalse(result["changed"])
        self.assertEqual(device.writes, [])

    def test_adopts_exact_scheduled_job_without_restaging(self):
        state = snapshot()
        state["pending_bios"] = copy.deepcopy(DESIRED)
        state["jobs"] = [job()]
        device = FakeDevice(state)
        device.after_reset = snapshot()
        device.after_reset["bios"]["Attributes"].update(DESIRED)
        result = self.run_bios(device, apply=True, allow_reboot=True, existing_job_id=JID)
        self.assertEqual(device.writes, [("reset", "GracefulRestart")])
        self.assertTrue(result["converged"])
        self.assertTrue(result["reset_requested"])
        self.assertEqual(result["job_id"], JID)

    def test_ambiguous_existing_job_never_resets_or_restages(self):
        state = snapshot()
        state["pending_bios"] = copy.deepcopy(DESIRED)
        state["jobs"] = [job(), job(job_id="JID_456")]
        device = FakeDevice(state)
        with self.assertRaises(lifecycle.LifecycleError) as raised:
            self.run_bios(device, apply=True, allow_reboot=True, existing_job_id=JID)
        self.assertFalse(raised.exception.reset_requested)
        self.assertEqual(device.writes, [])

    def test_completed_job_does_not_replace_actual_verification(self):
        state = snapshot()
        state["pending_bios"] = copy.deepcopy(DESIRED)
        state["jobs"] = [job()]
        device = FakeDevice(state)
        device.after_reset = snapshot()  # Job succeeded but live BIOS stayed unchanged.
        with self.assertRaises(lifecycle.LifecycleError) as raised:
            self.run_bios(device, apply=True, allow_reboot=True, existing_job_id=JID)
        self.assertEqual(device.writes, [("reset", "GracefulRestart")])
        self.assertEqual(raised.exception.job_id, JID)
        self.assertTrue(raised.exception.reset_requested)

    def test_not_ready_never_resets_or_restages(self):
        state = snapshot()
        state["pending_bios"] = copy.deepcopy(DESIRED)
        state["jobs"] = [job("Starting")]
        device = FakeDevice(state)
        device.ready_job = job("Starting")
        with patch.object(lifecycle.time, "sleep"), patch.object(lifecycle.time, "monotonic", side_effect=range(100)):
            with self.assertRaises(lifecycle.LifecycleError) as raised:
                self.run_bios(device, apply=True, allow_reboot=True, existing_job_id=JID,
                              readiness_timeout=1, poll_interval=1)
        self.assertEqual(raised.exception.job_id, JID)
        self.assertFalse(raised.exception.reset_requested)
        self.assertEqual(device.writes, [])

    def test_fresh_bios_import_waits_for_ready_before_reset(self):
        device = FakeDevice()
        device.after_stage = snapshot()
        importing = job("Paused", JobType="ImportConfiguration", PercentComplete=20,
                        MessageId="SYS296")
        device.after_stage["jobs"] = [importing]
        device.ready_job = importing
        device.completed_job = job("Completed", JobType="ImportConfiguration")
        device.after_reset = snapshot()
        device.after_reset["bios"]["Attributes"].update(DESIRED)
        result = self.run_bios(device, apply=True, allow_reboot=True)
        self.assertEqual(device.writes, [("stage_bios", DESIRED), ("reset", "GracefulRestart")])
        self.assertTrue(result["changed"])
        self.assertTrue(result["converged"])
        self.assertEqual(result["job_id"], JID)
        self.assertTrue(result["reset_requested"])
        self.assertEqual(result["diff"], DESIRED)
        self.assertEqual(result["current"], DESIRED)

    def test_order_immediate_success_requires_actual_state_without_reset(self):
        desired = ["Boot0002", "Boot0001"]
        device = FakeDevice()
        device.stage_id = ""
        device.after_stage = snapshot()
        device.after_stage["system"]["Boot"]["BootOrder"] = desired
        sequence = device.after_stage["sources"]["Attributes"]["UefiBootSeq"]
        sequence[0]["Index"], sequence[1]["Index"] = 1, 0
        result = lifecycle.reconcile(device, stage="order", desired=desired,
                                     apply=True, allow_reboot=True)
        self.assertEqual(device.writes, [("stage_order", desired)])
        self.assertTrue(result["changed"])
        self.assertTrue(result["converged"])
        self.assertEqual(result["job_id"], "")
        self.assertFalse(result["reset_requested"])

    def test_order_queued_job_preserves_verified_reboot_history(self):
        desired = ["Boot0002", "Boot0001"]
        rid = {"Id": "RID_123", "JobType": "RebootNoForce", "JobState": "RebootCompleted",
               "PercentComplete": 100, "@odata.id":
               "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/RID_123"}
        state = snapshot()
        state["jobs"] = [rid]
        device = FakeDevice(state)
        device.after_stage = copy.deepcopy(state)
        device.after_stage["pending_system"]["Boot"]["BootOrder"] = desired
        device.after_stage["jobs"].append(job())
        device.after_reset = copy.deepcopy(state)
        device.after_reset["system"]["Boot"]["BootOrder"] = desired
        sequence = device.after_reset["sources"]["Attributes"]["UefiBootSeq"]
        sequence[0]["Index"], sequence[1]["Index"] = 1, 0
        result = lifecycle.reconcile(device, stage="order", desired=desired,
                                     apply=True, allow_reboot=True)
        self.assertEqual(device.writes, [("stage_order", desired), ("reset", "GracefulRestart")])
        self.assertEqual(result["job_id"], JID)
        self.assertTrue(result["converged"])
        self.assertTrue(result["reset_requested"])

    def test_explicit_requeue_deletes_only_owned_job_before_new_import(self):
        state = snapshot()
        state["pending_bios"] = copy.deepcopy(DESIRED)
        state["jobs"] = [job()]
        device = FakeDevice(state)
        device.after_delete = snapshot()
        device.stage_id = "JID_456"
        importing = job("Paused", job_id="JID_456", JobType="ImportConfiguration",
                        PercentComplete=20, MessageId="SYS296")
        device.after_stage = snapshot()
        device.after_stage["jobs"] = [importing]
        device.ready_job = importing
        device.completed_job = job("Completed", job_id="JID_456", JobType="ImportConfiguration")
        device.after_reset = snapshot()
        device.after_reset["bios"]["Attributes"].update(DESIRED)
        device.task = {"Id": JID, "TaskState": "Starting", "TaskStatus": "OK", "PercentComplete": 0}
        original_get_task = device.get_task

        def task_for_job(job_id):
            task = original_get_task(job_id)
            task["Id"] = job_id
            return task

        device.get_task = task_for_job
        result = self.run_bios(device, apply=True, allow_reboot=True, requeue_job_id=JID)
        self.assertEqual(device.writes, [("delete_job", JID), ("stage_bios", DESIRED),
                                         ("reset", "GracefulRestart")])
        self.assertEqual(result["job_id"], "JID_456")
        self.assertTrue(result["converged"])

"""Pure storage consumers with synthetic Redfish documents; no device access."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

from ansible.errors import AnsibleFilterError
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar, trust_as_template

ROOT = Path(__file__).resolve().parents[1] / "ansible/roles/idrac/filter_plugins"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


storage = load("idrac_storage")
idrac = load("idrac")
SYSTEM = "/redfish/v1/Systems/System.Embedded.1"
BASE = SYSTEM + "/Storage/"
CTRL = "RAID.Integrated.1-1"
DISKS = [f"Disk.Bay.{bay}:Enclosure.Internal.0-1:{CTRL}" for bay in (0, 1)]
JOB_BASE = "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs"
HEALTHY = {"Health": "OK", "State": "Enabled"}


def resource(path, **values):
    return {"@odata.id": path, **values}


def settings(path):
    return {"SettingsObject": resource(path)}


class StoragePolicyTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "system": resource(SYSTEM, Id="System.Embedded.1", Model="PowerEdge R640",
                               Boot={"BootSourceOverrideMode": "UEFI"},
                               **{"@Redfish.Settings": settings(SYSTEM + "/Settings")}),
            "manager": resource("/redfish/v1/Managers/iDRAC.Embedded.1"),
            "storage_collection": resource(BASE.rstrip("/"), Members=[resource(BASE + CTRL)],
                                           **{"Members@odata.count": 1}),
            "bios": resource(SYSTEM + "/Bios", Attributes={"BootMode": "Uefi"},
                             **{"@Redfish.Settings": settings(SYSTEM + "/Bios/Settings")}),
            "sources": resource(SYSTEM + "/Oem/Dell/DellBootSources",
                                **{"@Redfish.Settings": settings(SYSTEM + "/Oem/Dell/DellBootSources/Settings")}),
            "attributes": [],
            "controllers": [resource(BASE + CTRL, Id=CTRL, Name="PERC H740P Mini",
                                     Status=copy.deepcopy(HEALTHY),
                                     StorageControllers=[{"SupportedRAIDTypes": ["RAID0", "RAID1"]}],
                                     Oem={"Dell": {"DellController": {"CurrentControllerMode": "RAID"}}},
                                     Drives=[resource(BASE + "Drives/" + disk) for disk in DISKS],
                                     Volumes=resource(BASE + CTRL + "/Volumes"),
                                     **{"@Redfish.Settings": settings(BASE + CTRL + "/Settings")})],
            "drives": [resource(BASE + "Drives/" + disk, Id=disk, Name=f"Physical Disk {bay}",
                                Status=copy.deepcopy(HEALTHY), CapacityBytes=799_535_005_696,
                                Protocol="SATA", MediaType="SSD",
                                Oem={"Dell": {"DellPhysicalDisk": {"RaidStatus": "Ready"}}})
                       for bay, disk in enumerate(DISKS)],
            "volume_collections": [resource(BASE + CTRL + "/Volumes", Members=[],
                                            **{"Members@odata.count": 0,
                                               "@Redfish.OperationApplyTimeSupport": {"SupportedValues": ["Immediate", "OnReset"]}})],
            "volumes": [],
            "pending": {
                SYSTEM + "/Settings": {"Boot": {"BootSourceOverrideMode": "UEFI", "BootOrder": [],
                                                "StopBootOnFault": None}, "AssetTag": None},
                SYSTEM + "/Bios/Settings": {"Attributes": {}, "Oem": {"Dell": {"Jobs": resource(JOB_BASE)}}},
                SYSTEM + "/Oem/Dell/DellBootSources/Settings": {"Attributes": {}},
                BASE + CTRL + "/Settings": {},
            },
            "job_collections": [resource(JOB_BASE, Members=[], **{"Members@odata.count": 0})],
            "jobs": [],
        }

    def exact_volume(self):
        volume_id = "Disk.Virtual.0:" + CTRL
        volume = resource(BASE + CTRL + "/Volumes/" + volume_id, Id=volume_id, Name="r640-raid0",
                          RAIDType="RAID0", CapacityBytes=1_599_070_011_392,
                          Status=copy.deepcopy(HEALTHY), Encrypted=False,
                          ReadCachePolicy="Off", WriteCachePolicy="WriteThrough",
                          Oem={"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
                          Drives=[resource(BASE + "Drives/" + disk) for disk in DISKS])
        self.state["volumes"] = [volume]
        self.state["volume_collections"][0].update(Members=[resource(volume["@odata.id"])],
                                                   **{"Members@odata.count": 1})
        for drive in self.state["drives"]:
            drive["Oem"]["Dell"]["DellPhysicalDisk"]["RaidStatus"] = "Online"
        return volume

    def add_job(self, **updates):
        job = resource(JOB_BASE + "/JID_123", Id="JID_123", JobType="RealTimeNoRebootConfiguration",
                       JobState="Completed", PercentComplete=100)
        job.update(updates)
        self.state["jobs"].append(job)
        collection = self.state["job_collections"][0]
        collection["Members"].append(resource(job["@odata.id"]))
        collection["Members@odata.count"] += 1
        return job

    def rejects(self, mutate, action="inspect", check=False):
        original = copy.deepcopy(self.state)
        mutate(self.state)
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state, action, check)
        self.state = original

    def test_empty_controller_requires_explicit_apply_and_never_mutates_input(self):
        original = copy.deepcopy(self.state)
        for action, check, creates in (("inspect", False, False), ("inspect", True, False),
                                       ("apply", True, False), ("apply", False, True)):
            with self.subTest(action=action, check=check):
                result = storage.plan(self.state, action, check)
                self.assertEqual(result["create"], creates)
                self.assertTrue(result["would_create"])
                self.assertFalse(result["converged"])
        self.assertEqual(self.state, original)

    def test_create_request_sets_every_policy_without_modify_delete_reset_or_second_topology(self):
        result = storage.plan(self.state, "apply")
        self.assertEqual(result["module_args"], {
            "state": "present", "controller_id": CTRL, "name": "r640-raid0", "raid_type": "RAID0",
            "encrypted": False, "apply_time": "Immediate", "reboot_server": False,
            "force_reboot": False, "job_wait": False,
            "oem": {"Drives": [resource(BASE + "Drives/" + disk) for disk in DISKS],
                    "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
                    "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}}},
        })
        # Optional model/serial labels never choose different hardware.
        self.state["drives"][0].update(SerialNumber="untrusted", Model="other label")
        self.assertEqual(storage.plan(self.state, "apply")["module_args"], result["module_args"])

    def test_exact_existing_online_array_converges_without_a_module_request(self):
        self.exact_volume()
        original = copy.deepcopy(self.state)
        for action, check in (("inspect", False), ("apply", False), ("apply", True)):
            result = storage.plan(self.state, action, check)
            self.assertTrue(result["converged"])
            self.assertFalse(result["create"])
            self.assertFalse(result["would_create"])
            self.assertEqual(result["module_args"], {})
        self.assertEqual(self.state, original)

    def test_wrong_controller_bays_mode_and_duplicate_names_block_even_check_mode(self):
        for mutate in (
            lambda s: s["controllers"][0].update(Id="RAID.Slot.1-1"),
            lambda s: s["controllers"][0].update(Name="PERC H730 Mini"),
            lambda s: s["controllers"][0]["Oem"]["Dell"]["DellController"].update(CurrentControllerMode="HBA"),
            lambda s: s["controllers"][0].update(StorageControllers=[]),
            lambda s: s["controllers"][0]["StorageControllers"][0].update(SupportedRAIDTypes=["RAID1"]),
            lambda s: s["controllers"][0]["Drives"][0].update({"@odata.id": BASE + "Drives/Disk.Bay.2:" + CTRL}),
            lambda s: s["controllers"][0]["Drives"].append(s["controllers"][0]["Drives"][0]),
            lambda s: s["drives"][0].update(Id=DISKS[1]),
            lambda s: s["drives"][0].update(Name=" Physical Disk 1 "),
            lambda s: s["drives"][0].update(Name=" "),
            lambda s: s["drives"].pop(),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate, "apply", True)

    def test_foreign_nonready_unhealthy_and_wrong_disk_class_stop_creation(self):
        for mutate in (
            lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].update(RaidStatus="Foreign"),
            lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].update(RaidStatus="Online"),
            lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].update(RaidStatus="NonRAID"),
            lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].pop("RaidStatus"),
            lambda s: s["controllers"][0]["Oem"]["Dell"]["DellController"].update(ForeignConfig=True),
            lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].update(ForeignState="Foreign"),
            lambda s: s["drives"][0]["Status"].update(Health="Warning"),
            lambda s: s["drives"][0]["Status"].update(State="Disabled"),
            lambda s: s["controllers"][0].update(Operations=[{"OperationName": "Reset"}]),
            lambda s: s["drives"][0].update(Protocol="SAS"),
            lambda s: s["drives"][0].update(MediaType="HDD"),
            lambda s: s["drives"][0].update(CapacityBytes=400_000_000_000),
            lambda s: s["drives"][0].pop("CapacityBytes"),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate)

    def test_immediate_is_mandatory_and_never_falls_back_to_onreset(self):
        for mutate in (
            lambda s: s["volume_collections"][0].pop("@Redfish.OperationApplyTimeSupport"),
            lambda s: s["volume_collections"][0]["@Redfish.OperationApplyTimeSupport"].update(SupportedValues=["OnReset"]),
        ):
            self.rejects(mutate)
        self.exact_volume()
        self.rejects(lambda s: s["volume_collections"][0].pop("@Redfish.OperationApplyTimeSupport"))

    def test_name_only_and_changed_topology_never_authorize_an_update(self):
        self.exact_volume()
        for mutate in (
            lambda s: s["volumes"][0].update(Name="other"),
            lambda s: s["volumes"][0].update(RAIDType="RAID1", VolumeType="NonRedundant"),
            lambda s: s["volumes"][0].update(Id="Disk.Virtual.0:RAID.Slot.1-1"),
            lambda s: s["volumes"][0]["Drives"].pop(),
            lambda s: s["volumes"][0]["Drives"][0].update({"@odata.id": BASE + "Drives/Disk.Bay.2:" + CTRL}),
            lambda s: s["volumes"][0].update(Links={"Drives": [resource(BASE + "Drives/" + DISKS[0])] }),
            lambda s: s["volumes"][0].update(CapacityBytes=1_499_999_999_999),
            lambda s: s["volumes"][0].update(CapacityBytes=1_599_070_011_393),
            lambda s: s["volumes"].append(copy.deepcopy(s["volumes"][0])),
            lambda s: s["volume_collections"][0].update(Members=[]),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate, "apply")

    def test_each_existing_cache_and_encryption_field_is_independently_required(self):
        self.exact_volume()
        for key, wrong in (("ReadCachePolicy", "ReadAhead"), ("WriteCachePolicy", "ProtectedWriteBack"),
                           ("Encrypted", True), ("Encrypted", "false")):
            self.rejects(lambda s: s["volumes"][0].update({key: wrong}))
            self.rejects(lambda s: s["volumes"][0].pop(key))
        self.rejects(lambda s: s["volumes"][0]["Oem"]["Dell"]["DellVolume"].update(DiskCachePolicy="Enabled"))
        self.rejects(lambda s: s["volumes"][0]["Oem"]["Dell"].pop("DellVolume"))

    def test_legacy_type_is_used_only_if_raidtype_is_absent(self):
        volume = self.exact_volume()
        volume.pop("RAIDType")
        volume["VolumeType"] = "NonRedundant"
        self.assertTrue(storage.plan(self.state)["converged"])
        for value in ("RAID1", "", None):
            self.rejects(lambda s: s["volumes"][0].update(RAIDType=value))
        self.rejects(lambda s: s["volumes"][0].update(VolumeType="Mirrored"))
        # Newer member representation is also validated independently.
        volume = self.state["volumes"][0]
        volume["Links"] = {"Drives": volume.pop("Drives")}
        self.assertTrue(storage.plan(self.state)["converged"])
        volume["Drives"] = []
        self.assertTrue(storage.plan(self.state)["converged"])

    def test_missing_pending_namespaces_unknown_work_and_incomplete_jobs_fail_closed(self):
        for mutate in (
            lambda s: s["pending"].pop(SYSTEM + "/Settings"),
            lambda s: s["bios"].pop("@Redfish.Settings"),
            lambda s: s["pending"][SYSTEM + "/Bios/Settings"]["Attributes"].update(ProcVirtualization="Enabled"),
            lambda s: s["pending"][SYSTEM + "/Settings"]["Boot"].update(BootSourceOverrideTarget="Pxe"),
            lambda s: s["pending"][BASE + CTRL + "/Settings"].update(UnknownSetting=True),
            lambda s: s["pending"][BASE + CTRL + "/Settings"].update(Oem={"Dell": {"ResetConfig": True}}),
            lambda s: s["bios"].update(ResetBiosToDefaultsPending=True),
            lambda s: s["job_collections"][0].update({"Members@odata.nextLink": JOB_BASE + "?page=2"}),
            lambda s: s["job_collections"][0].update({"Members@odata.count": 1}),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate)
        for state in ("Running", "Scheduled", "Unknown", ""):
            self.add_job(JobState=state)
            with self.subTest(state=state), self.assertRaises(AnsibleFilterError):
                storage.plan(self.state)
            self.setUp()
        self.add_job()
        self.assertEqual(storage.plan(self.state)["previous_job_ids"], ["JID_123"])
        self.state["jobs"] = []
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state)

    def test_advertised_nested_settings_cannot_be_silently_skipped(self):
        nested = self.state["controllers"][0]["StorageControllers"][0]
        nested["MemberId"] = "0"
        nested["@Redfish.Settings"] = settings(BASE + CTRL + "/Controllers/0/Settings")
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state)
        self.state["pending"][BASE + CTRL + "/Controllers/0/Settings"] = {"MemberId": "0"}
        self.assertTrue(storage.plan(self.state)["would_create"])

    def test_only_known_schema_fillers_are_neutral(self):
        self.state["pending"][SYSTEM + "/Oem/Dell/DellBootSources/Settings"] = {
            "Attributes": {"UefiBootSeq": []}}
        self.assertTrue(storage.plan(self.state)["would_create"])
        for empty in (None, [], {}, False):
            self.rejects(lambda s: s["pending"][SYSTEM + "/Settings"]["Boot"].update(Unknown=empty))
            self.rejects(lambda s: s["pending"][SYSTEM + "/Bios/Settings"]["Attributes"].update(Unknown=empty))

    def test_current_volume_settings_echo_is_not_a_pending_mutation(self):
        volume = self.exact_volume()
        pending_uri = volume["@odata.id"] + "/Settings"
        volume["@Redfish.Settings"] = settings(pending_uri)
        self.state["pending"][pending_uri] = copy.deepcopy(volume)
        self.assertTrue(storage.plan(self.state)["converged"])
        for key, wrong in (("ReadCachePolicy", "ReadAhead"), ("Encrypted", True), ("Name", "other")):
            self.rejects(lambda s: s["pending"][pending_uri].update({key: wrong}))
        self.rejects(lambda s: s["pending"][pending_uri].update(Unknown={"@odata.id": SYSTEM}))
        self.rejects(lambda s: s["pending"][pending_uri].update({"@Redfish.OperationApplyTime": "OnReset"}))
        for empty in (None, [], {}, False):
            self.rejects(lambda s: s["pending"][pending_uri].update(Unknown=empty))
        for change in ({"Encrypted": None}, {"ReadCachePolicy": None},
                       {"Drives": []}, {"Links": {"Drives": []}}):
            self.rejects(lambda s: s["pending"][pending_uri].update(change))

    def test_truncated_controller_drive_volume_and_job_inventory_is_never_empty_proof(self):
        for mutate in (
            lambda s: s["storage_collection"].update({"Members@odata.count": 2}),
            lambda s: s["storage_collection"].update({"Members@odata.nextLink": BASE + "?page=2"}),
            lambda s: s["controllers"][0].update({"Drives@odata.count": 3}),
            lambda s: s["controllers"][0].update({"Drives@odata.nextLink": BASE + "Drives?page=2"}),
            lambda s: s["volume_collections"][0].update({"Members@odata.count": 1}),
            lambda s: s["volume_collections"][0].update({"Members@odata.nextLink": BASE + CTRL + "/Volumes?page=2"}),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate, "apply", True)
        self.exact_volume()
        self.rejects(lambda s: s["volumes"][0].update({"Drives@odata.count": 3}))
        self.rejects(lambda s: s["volumes"][0].update({"Drives@odata.nextLink": BASE + "Drives?page=2"}))

    def test_real_templar_wrappers_preserve_fillers_sizes_counts_echoes_and_jobs(self):
        self.state["system"]["Boot"]["BootOrder"] = ["Boot0001"]
        self.state["controllers"][0]["Drives@odata.count"] = 2
        self.add_job()

        def consume_fixture(fixture):
            state = fixture["state"]
            pending_order = state["pending"][SYSTEM + "/Settings"]["Boot"]["BootOrder"]
            capacity = state["drives"][0]["CapacityBytes"]
            self.assertIsInstance(pending_order, list)
            self.assertIsNot(type(pending_order), list)
            self.assertIsInstance(capacity, int)
            self.assertIsNot(type(capacity), int)
            self.assertIsNot(type(state["system"]["Model"]), str)
            self.assertIsNot(type(state["jobs"][0]["PercentComplete"]), int)
            self.assertTrue(storage.same_pending(
                pending_order, state["system"]["Boot"]["BootOrder"],
                ("Boot", "BootOrder"), storage.pending_fillers(state["system"])))
            self.assertTrue(storage.same_pending(
                state["system"]["Model"], "PowerEdge R640", ("Model",), {}))
            self.assertFalse(storage.same_pending(fixture["zero"], False, ("value",), {}))
            self.assertFalse(storage.same_pending(fixture["false"], 0, ("value",), {}))
            self.assertTrue(storage.job_complete(state["jobs"][0], "JID_123"))
            return storage.plan(state, "apply", True)

        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    volume = self.exact_volume()
                    pending_uri = volume["@odata.id"] + "/Settings"
                    volume["@Redfish.Settings"] = settings(pending_uri)
                    self.state["pending"][pending_uri] = copy.deepcopy(volume)
                # YAML parsing supplies real Origin-tagged scalars; the filter call
                # supplies Ansible's lazy containers, not hand-built subclasses.
                fixture = DataLoader().load(
                    "---\n" + json.dumps({"state": self.state, "zero": 0, "false": False}),
                    file_name=str(Path(__file__).resolve()))
                templar = Templar(variables={"fixture": fixture})
                templar._engine.environment.filters["consume_storage_fixture"] = consume_fixture
                result = templar.evaluate_expression(
                    trust_as_template("fixture | consume_storage_fixture"))
                self.assertEqual(result["converged"], existing)
                self.assertEqual(result["would_create"], not existing)
                self.assertFalse(result["create"])

    def test_boolean_collection_counts_are_not_integer_zero(self):
        self.rejects(lambda s: s["volume_collections"][0].update({"Members@odata.count": False}))
        self.rejects(lambda s: s["job_collections"][0].update({"Members@odata.count": False}))

    def test_malformed_consumer_inputs_fail_without_echoing_data(self):
        for state in (None, {}, {"system": "sensitive-input"}):
            with self.subTest(state=state), self.assertRaises(AnsibleFilterError) as error:
                storage.plan(state)
            self.assertNotIn("sensitive-input", str(error.exception))
        for action, check in (("create", False), ("inspect", "false"), ("apply", 1), ({}, False)):
            with self.subTest(action=action, check=check), self.assertRaises(AnsibleFilterError):
                storage.plan(self.state, action, check)


class StorageJobTests(unittest.TestCase):
    def test_only_new_exact_returned_jobs_can_be_followed(self):
        result = {"task": {"id": "JID_123", "uri": JOB_BASE + "/JID_123"}}
        self.assertEqual(storage.job_result(result, ["JID_122"]), result["task"])
        for value, old in ((result, ["JID_123"]), ({}, []),
                           ({"task": {"id": "JID_123", "uri": "https://other/Jobs/JID_123"}}, []),
                           ({"task": {"id": "JID_123", "uri": JOB_BASE + "/JID_124"}}, [])):
            with self.subTest(value=value, old=old), self.assertRaises(AnsibleFilterError):
                storage.job_result(value, old)

    def test_completion_requires_actual_successful_realtime_job_not_echo_or_scheduled(self):
        job = {"Id": "JID_123", "JobType": "RealTimeNoRebootConfiguration",
               "JobState": "Completed", "PercentComplete": 100}
        self.assertTrue(storage.job_complete(job, "JID_123"))
        self.assertFalse(storage.job_complete({**job, "JobState": "Scheduled"}, "JID_123"))
        self.assertFalse(storage.job_complete({**job, "PercentComplete": 99}, "JID_123"))
        for change in ({"Id": "JID_124"}, {"JobType": "RAIDConfiguration"},
                       {"JobType": "ImportConfiguration"}, {"JobState": "Failed"},
                       {"JobState": "Unknown"}, {"Status": {"Health": "Critical"}},
                       {"TaskStatus": "Critical"}, {"PercentComplete": True}):
            with self.subTest(change=change), self.assertRaises(AnsibleFilterError):
                storage.job_complete({**job, **change}, "JID_123")


class StorageURITests(unittest.TestCase):
    def test_actual_colon_disk_and_volume_members_remain_local(self):
        drive = BASE + "Drives/" + DISKS[0]
        volume = BASE + CTRL + "/Volumes/Disk.Virtual.0:" + CTRL
        self.assertEqual(idrac.path(drive), drive)
        self.assertEqual(idrac.members({"Members": [resource(drive), resource(volume)],
                                       "Members@odata.count": 2}), [drive, volume])
        for invalid in ("https://other/redfish/v1/Drives/1", "//other/redfish/v1/Drives/1",
                        "/redfish/v1/../Sessions", "/redfish/v1/Storage//Drives/1",
                        "/redfish/v1/Storage/%2e%2e/1", drive + "?q=1", drive + "\r\nX: evil",
                        drive + "\x00", "/redfish/v1/https://other/Drives/1"):
            with self.subTest(invalid=invalid), self.assertRaises(AnsibleFilterError):
                idrac.path(invalid)


if __name__ == "__main__":
    unittest.main()

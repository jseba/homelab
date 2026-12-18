"""Pure storage consumers with synthetic Redfish documents; no device access."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("ANSIBLE_LOCAL_TEMP", str(Path(tempfile.gettempdir()) / "ansible-local"))

from ansible.errors import AnsibleFilterError
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar, trust_as_template

ROOT = Path(__file__).resolve().parents[1] / "ansible/roles/idrac/filter_plugins"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/collections"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


storage = load("idrac_storage")
idrac_filters = load("idrac").FilterModule().filters()
SYSTEM = "/redfish/v1/Systems/System.Embedded.1"
BASE = SYSTEM + "/Storage/"
CTRL = "RAID.Integrated.1-1"
DISKS = [f"Disk.Bay.{bay}:Enclosure.Internal.0-1:{CTRL}" for bay in (0, 1, 2)]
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

    def set_bays(self, bays):
        disks = [f"Disk.Bay.{bay}:Enclosure.Internal.0-1:{CTRL}" for bay in bays]
        self.state["controllers"][0]["Drives"] = [resource(BASE + "Drives/" + disk) for disk in disks]
        self.state["drives"] = [
            resource(BASE + "Drives/" + disk, Id=disk, Name=f"Physical Disk {bay}",
                     Status=copy.deepcopy(HEALTHY), CapacityBytes=799_535_005_696,
                     Protocol="SATA", MediaType="SSD",
                     Oem={"Dell": {"DellPhysicalDisk": {"RaidStatus": "Ready"}}})
            for bay, disk in zip(bays, disks)
        ]

    def add_volume(self, index, name, bays, capacity):
        volume_id = f"Disk.Virtual.{index}:{CTRL}"
        drive_map = {drive["Id"]: drive for drive in self.state["drives"]}
        member_ids = [f"Disk.Bay.{bay}:Enclosure.Internal.0-1:{CTRL}" for bay in bays]
        volume = resource(
            BASE + CTRL + "/Volumes/" + volume_id,
            Id=volume_id,
            Name=name,
            RAIDType="RAID0",
            CapacityBytes=capacity,
            Status=copy.deepcopy(HEALTHY),
            Encrypted=False,
            ReadCachePolicy="Off",
            WriteCachePolicy="WriteThrough",
            Oem={"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
            Drives=[resource(drive_map[disk_id]["@odata.id"]) for disk_id in member_ids],
        )
        self.state["volumes"].append(volume)
        collection = self.state["volume_collections"][0]
        collection["Members"].append(resource(volume["@odata.id"]))
        collection["Members@odata.count"] = len(collection["Members"])
        for disk_id in member_ids:
            drive_map[disk_id]["Oem"]["Dell"]["DellPhysicalDisk"]["RaidStatus"] = "Online"
        return volume

    def exact_converged_volumes(self):
        v0 = self.add_volume(0, "r640-os", (0,), 799_535_005_696)
        v1 = self.add_volume(1, "r640-linstor", (1, 2), 1_599_070_011_392)
        return v0, v1

    def exact_elastic_volume(self):
        self.set_bays((0,))
        return self.add_volume(0, "r640-os", (0,), 799_535_005_696)

    def add_job(self, **updates):
        job = resource(JOB_BASE + "/JID_123", Id="JID_123", JobType="RealTimeNoRebootConfiguration",
                       JobState="Completed", PercentComplete=100)
        job.update(updates)
        self.state["jobs"].append(job)
        collection = self.state["job_collections"][0]
        collection["Members"].append(resource(job["@odata.id"]))
        collection["Members@odata.count"] += 1
        return job

    def rejects(self, mutate, action="inspect", check=False, profile="converged_3ssd"):
        original = copy.deepcopy(self.state)
        mutate(self.state)
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state, action, check, profile)
        self.state = original

    def test_empty_controller_requires_explicit_apply_and_never_mutates_input(self):
        for profile, bays, expected_volumes in (
            ("converged_3ssd", (0, 1, 2), ["r640-os", "r640-linstor"]),
            ("elastic_1ssd", (0,), ["r640-os"]),
        ):
            self.setUp()
            self.set_bays(bays)
            original = copy.deepcopy(self.state)
            for action, check, creates in (("inspect", False, False), ("inspect", True, False),
                                           ("apply", True, False), ("apply", False, True)):
                with self.subTest(profile=profile, action=action, check=check):
                    result = storage.plan(self.state, action, check, profile)
                    self.assertEqual(result["profile"], profile)
                    self.assertEqual(result["volumes"], expected_volumes)
                    self.assertEqual(result["missing_volumes"], expected_volumes)
                    self.assertEqual(result["create"], creates)
                    self.assertTrue(result["would_create"])
                    self.assertFalse(result["converged"])
            self.assertEqual(self.state, original)

    def test_converged_3ssd_create_bodies_match_exact_r640_wire_policy(self):
        result = storage.plan(self.state, "apply", False, "converged_3ssd")
        self.assertEqual(result["volume_collection"], BASE + CTRL + "/Volumes")
        self.assertNotIn("module_args", result)
        expected_os = {
            "Name": "r640-os", "RAIDType": "RAID0", "Encrypted": False,
            "@Redfish.OperationApplyTime": "Immediate",
            "Drives": [resource(BASE + "Drives/" + DISKS[0])],
            "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
            "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
        }
        expected_linstor = {
            "Name": "r640-linstor", "RAIDType": "RAID0", "Encrypted": False,
            "@Redfish.OperationApplyTime": "Immediate",
            "Drives": [resource(BASE + "Drives/" + DISKS[1]), resource(BASE + "Drives/" + DISKS[2])],
            "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
            "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
        }
        self.assertEqual(result["create_bodies"], [expected_os, expected_linstor])
        self.assertEqual(result["create_body"], expected_os)
        # Optional model/serial labels never choose different hardware.
        self.state["drives"][0].update(SerialNumber="untrusted", Model="other label")
        self.assertEqual(storage.plan(self.state, "apply", False, "converged_3ssd")["create_bodies"],
                         result["create_bodies"])

    def test_converged_3ssd_partial_one_of_two_queues_only_remaining_volume(self):
        # Case 1: VD0 (r640-os) already converged on Bay 0; Bays 1-2 Ready for VD1 (r640-linstor).
        self.add_volume(0, "r640-os", (0,), 799_535_005_696)
        result = storage.plan(self.state, "apply", False, "converged_3ssd")
        self.assertFalse(result["converged"])
        self.assertTrue(result["would_create"])
        self.assertTrue(result["create"])
        self.assertEqual(result["missing_volumes"], ["r640-linstor"])
        self.assertEqual(len(result["create_bodies"]), 1)
        self.assertEqual(result["create_body"]["Name"], "r640-linstor")
        self.assertEqual(result["create_body"]["Drives"],
                         [resource(BASE + "Drives/" + DISKS[1]), resource(BASE + "Drives/" + DISKS[2])])
        # Present volume bay must be Online and missing volume bays must remain Ready.
        self.rejects(lambda s: s["drives"][0]["Oem"]["Dell"]["DellPhysicalDisk"].update(RaidStatus="Ready"), "apply")
        self.rejects(lambda s: s["drives"][1]["Oem"]["Dell"]["DellPhysicalDisk"].update(RaidStatus="Online"), "apply")

        # Case 2: VD1 (r640-linstor) already converged on Bays 1-2; Bay 0 Ready for VD0 (r640-os).
        self.setUp()
        self.add_volume(1, "r640-linstor", (1, 2), 1_599_070_011_392)
        result = storage.plan(self.state, "apply", False, "converged_3ssd")
        self.assertFalse(result["converged"])
        self.assertEqual(result["missing_volumes"], ["r640-os"])
        self.assertEqual(len(result["create_bodies"]), 1)
        self.assertEqual(result["create_body"]["Name"], "r640-os")
        self.assertEqual(result["create_body"]["Drives"], [resource(BASE + "Drives/" + DISKS[0])])

    def test_exact_existing_online_arrays_converge_without_a_create_body(self):
        for profile, setup_fn in (
            ("converged_3ssd", self.exact_converged_volumes),
            ("elastic_1ssd", self.exact_elastic_volume),
        ):
            self.setUp()
            setup_fn()
            original = copy.deepcopy(self.state)
            for action, check in (("inspect", False), ("apply", False), ("apply", True)):
                with self.subTest(profile=profile, action=action, check=check):
                    result = storage.plan(self.state, action, check, profile)
                    self.assertTrue(result["converged"])
                    self.assertFalse(result["create"])
                    self.assertFalse(result["would_create"])
                    self.assertEqual(result["missing_volumes"], [])
                    self.assertEqual(result["create_body"], {})
                    self.assertEqual(result["create_bodies"], [])
                    self.assertEqual(result["volume_collection"], BASE + CTRL + "/Volumes")
                    self.assertNotIn("module_args", result)
            self.assertEqual(self.state, original)

    def test_elastic_1ssd_profile_enforces_single_bay0_os_volume(self):
        self.set_bays((0,))
        result = storage.plan(self.state, "apply", False, "elastic_1ssd")
        self.assertEqual(result["profile"], "elastic_1ssd")
        self.assertEqual(result["volumes"], ["r640-os"])
        self.assertEqual(result["missing_volumes"], ["r640-os"])
        self.assertEqual(result["create_bodies"], [{
            "Name": "r640-os", "RAIDType": "RAID0", "Encrypted": False,
            "@Redfish.OperationApplyTime": "Immediate",
            "Drives": [resource(BASE + "Drives/" + DISKS[0])],
            "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
            "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
        }])
        # Extra installed SSDs or wrong bay must fail closed on elastic_1ssd.
        for bad_bays in ((1,), (0, 1), (0, 1, 2)):
            with self.subTest(bad_bays=bad_bays):
                self.setUp()
                self.set_bays(bad_bays)
                with self.assertRaises(AnsibleFilterError):
                    storage.plan(self.state, "inspect", False, "elastic_1ssd")
        # Single-drive capacity bounds and volume name must match r640-os on elastic_1ssd.
        self.setUp()
        self.exact_elastic_volume()
        self.rejects(lambda s: s["volumes"][0].update(Name="r640-linstor"), "apply", False, "elastic_1ssd")
        self.rejects(lambda s: s["volumes"][0].update(Name="r640-raid0"), "apply", False, "elastic_1ssd")
        self.rejects(lambda s: s["volumes"][0].update(CapacityBytes=749_999_999_999), "apply", False, "elastic_1ssd")
        self.rejects(lambda s: s["volumes"][0].update(CapacityBytes=810_000_000_001), "apply", False, "elastic_1ssd")

    def test_unknown_profiles_and_legacy_2drive_r640_raid0_fail_closed(self):
        for bad_profile in ("", "r640-raid0", "unknown", None, 123, True, ["converged_3ssd"]):
            with self.subTest(profile=bad_profile), self.assertRaises(AnsibleFilterError):
                storage.plan(self.state, "inspect", False, bad_profile)
        # An unmigrated 2-drive r640-raid0 layout fails closed on both profiles without deleting data.
        self.set_bays((0, 1))
        self.add_volume(0, "r640-raid0", (0, 1), 1_599_070_011_392)
        for profile in ("converged_3ssd", "elastic_1ssd"):
            with self.subTest(profile=profile), self.assertRaises(AnsibleFilterError):
                storage.plan(self.state, "apply", False, profile)
        # Even with 3 drives installed, a legacy r640-raid0 volume on bays 0-1 is rejected.
        self.setUp()
        self.add_volume(0, "r640-raid0", (0, 1), 1_599_070_011_392)
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state, "apply", False, "converged_3ssd")

    def test_wrong_controller_bays_mode_and_duplicate_names_block_even_check_mode(self):
        for mutate in (
            lambda s: s["controllers"][0].update(Id="RAID.Slot.1-1"),
            lambda s: s["controllers"][0].update(Name="PERC H730 Mini"),
            lambda s: s["controllers"][0]["Oem"]["Dell"]["DellController"].update(CurrentControllerMode="HBA"),
            lambda s: s["controllers"][0].update(StorageControllers=[]),
            lambda s: s["controllers"][0]["StorageControllers"][0].update(SupportedRAIDTypes=["RAID1"]),
            lambda s: s["controllers"][0]["Drives"][0].update({"@odata.id": BASE + "Drives/Disk.Bay.3:Enclosure.Internal.0-1:" + CTRL}),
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
        self.exact_converged_volumes()
        self.rejects(lambda s: s["volume_collections"][0].pop("@Redfish.OperationApplyTimeSupport"))

    def test_name_only_and_changed_topology_never_authorize_an_update(self):
        self.exact_converged_volumes()
        for mutate in (
            lambda s: s["volumes"][0].update(Name="other"),
            lambda s: s["volumes"][1].update(Name="r640-os"),
            lambda s: s["volumes"][1].update(RAIDType="RAID1", VolumeType="NonRedundant"),
            lambda s: s["volumes"][0].update(Id="Disk.Virtual.0:RAID.Slot.1-1"),
            lambda s: s["volumes"][1]["Drives"].pop(),
            lambda s: s["volumes"][0]["Drives"][0].update({"@odata.id": BASE + "Drives/" + DISKS[1]}),
            lambda s: s["volumes"][1]["Drives"][0].update({"@odata.id": BASE + "Drives/" + DISKS[0]}),
            lambda s: s["volumes"][1].update(Links={"Drives": [resource(BASE + "Drives/" + DISKS[1])]}),
            lambda s: s["volumes"][0].update(CapacityBytes=749_999_999_999),
            lambda s: s["volumes"][0].update(CapacityBytes=810_000_000_001),
            lambda s: s["volumes"][1].update(CapacityBytes=1_499_999_999_999),
            lambda s: s["volumes"][1].update(CapacityBytes=1_599_070_011_393),
            lambda s: s["volumes"].append(copy.deepcopy(s["volumes"][0])),
            lambda s: s["volume_collections"][0].update(Members=[]),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate, "apply")

    def test_each_existing_cache_and_encryption_field_is_independently_required(self):
        self.exact_converged_volumes()
        for idx in (0, 1):
            for key, wrong in (("ReadCachePolicy", "ReadAhead"), ("WriteCachePolicy", "ProtectedWriteBack"),
                               ("Encrypted", True), ("Encrypted", "false")):
                self.rejects(lambda s, i=idx, k=key, w=wrong: s["volumes"][i].update({k: w}))
                self.rejects(lambda s, i=idx, k=key: s["volumes"][i].pop(k))
            self.rejects(lambda s, i=idx: s["volumes"][i]["Oem"]["Dell"]["DellVolume"].update(DiskCachePolicy="Enabled"))
            self.rejects(lambda s, i=idx: s["volumes"][i]["Oem"]["Dell"].pop("DellVolume"))

    def test_legacy_type_is_used_only_if_raidtype_is_absent(self):
        v0, v1 = self.exact_converged_volumes()
        v1.pop("RAIDType")
        v1["VolumeType"] = "NonRedundant"
        self.assertTrue(storage.plan(self.state)["converged"])
        for value in ("RAID1", "", None):
            self.rejects(lambda s, val=value: s["volumes"][1].update(RAIDType=val))
        self.rejects(lambda s: s["volumes"][1].update(VolumeType="Mirrored"))
        # Newer member representation is also validated independently.
        v0["Links"] = {"Drives": v0.pop("Drives")}
        self.assertTrue(storage.plan(self.state)["converged"])
        v0["Drives"] = []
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

    def test_only_verified_completed_dell_reboot_records_are_historical(self):
        rid = "RID_954306668223"
        self.add_job(Id=rid, JobState="RebootCompleted", JobType="RebootNoForce",
                     **{"@odata.id": JOB_BASE + "/" + rid})
        result = storage.plan(self.state, "apply")
        self.assertTrue(result["create"])
        self.assertEqual(result["previous_job_ids"], [rid])
        for update in ({"JobState": "Scheduled"}, {"JobState": "Completed"},
                       {"JobType": "RAIDConfiguration"}, {"PercentComplete": 99},
                       {"Id": "RID_123"}):
            with self.subTest(update=update):
                self.rejects(lambda s, u=update: s["jobs"][0].update(u), "apply")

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
            self.rejects(lambda s, e=empty: s["pending"][SYSTEM + "/Settings"]["Boot"].update(Unknown=e))
            self.rejects(lambda s, e=empty: s["pending"][SYSTEM + "/Bios/Settings"]["Attributes"].update(Unknown=e))

    def test_current_volume_settings_echo_is_not_a_pending_mutation(self):
        v0, _ = self.exact_converged_volumes()
        pending_uri = v0["@odata.id"] + "/Settings"
        v0["@Redfish.Settings"] = settings(pending_uri)
        self.state["pending"][pending_uri] = copy.deepcopy(v0)
        self.assertTrue(storage.plan(self.state)["converged"])
        for key, wrong in (("ReadCachePolicy", "ReadAhead"), ("Encrypted", True), ("Name", "other")):
            self.rejects(lambda s, k=key, w=wrong: s["pending"][pending_uri].update({k: w}))
        self.rejects(lambda s: s["pending"][pending_uri].update(Unknown={"@odata.id": SYSTEM}))
        self.rejects(lambda s: s["pending"][pending_uri].update({"@Redfish.OperationApplyTime": "OnReset"}))
        for empty in (None, [], {}, False):
            self.rejects(lambda s, e=empty: s["pending"][pending_uri].update(Unknown=e))
        for change in ({"Encrypted": None}, {"ReadCachePolicy": None},
                       {"Drives": []}, {"Links": {"Drives": []}}):
            self.rejects(lambda s, c=change: s["pending"][pending_uri].update(c))

    def test_actual_settings_control_metadata_is_not_a_pending_delta(self):
        self.state["pending"][SYSTEM + "/Settings"]["@Redfish.SettingsApplyTime"] = {
            "@odata.type": "#Settings.v1_3_5.PreferredApplyTime", "ApplyTime": "OnReset"}
        for location in (SYSTEM + "/Bios/Settings",
                         SYSTEM + "/Oem/Dell/DellBootSources/Settings"):
            self.state["pending"][location]["Oem"] = {"Dell": {
                "@odata.context": "/redfish/v1/$metadata#DellSettings.DellSettings",
                "@odata.type": "#DellSettings.v1_0_0.DellSettings",
                "Jobs": resource(JOB_BASE)}}
        self.assertEqual(storage.pending_diagnostics(self.state), [])
        self.assertTrue(storage.plan(self.state)["would_create"])
        for mutate in (
            lambda s: s["pending"][SYSTEM + "/Settings"]["Boot"].update(BootSourceOverrideTarget="Pxe"),
            lambda s: s["pending"][SYSTEM + "/Bios/Settings"]["Attributes"].update(BootMode="Bios"),
            lambda s: s["pending"][SYSTEM + "/Bios/Settings"]["Oem"]["Dell"].update(Unknown={}),
            lambda s: s["pending"][SYSTEM + "/Settings"]["@Redfish.SettingsApplyTime"].update(Unknown=True),
            lambda s: s["pending"][SYSTEM + "/Bios/Settings"]["Oem"]["Dell"]["Jobs"].update(Unknown=True),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate)

    def test_controller_scoped_advertised_drive_uris_are_preserved(self):
        controller = self.state["controllers"][0]
        for drive in self.state["drives"]:
            drive["@odata.id"] = BASE + CTRL + "/Drives/" + drive["Id"]
        controller["Drives"] = [resource(drive["@odata.id"]) for drive in self.state["drives"]]
        expected = copy.deepcopy(controller["Drives"])
        self.state["drives"].reverse()
        controller["Drives"].reverse()
        planned = storage.plan(self.state, "apply")
        self.assertEqual(planned["create_bodies"][0]["Drives"], [expected[0]])
        self.assertEqual(planned["create_bodies"][1]["Drives"], expected[1:])
        v0, v1 = self.exact_converged_volumes()
        self.assertTrue(storage.plan(self.state)["converged"])
        for prefix in (
            "/redfish/v1/Systems/Other/Storage/" + CTRL + "/Drives/",
            BASE + "RAID.Other.1-1/Drives/",
        ):
            original = copy.deepcopy(self.state)
            for drive in self.state["drives"]:
                drive["@odata.id"] = prefix + drive["Id"]
            controller["Drives"] = [resource(drive["@odata.id"]) for drive in self.state["drives"]]
            by_id = {drive["Id"]: resource(drive["@odata.id"]) for drive in self.state["drives"]}
            v0["Drives"] = [by_id[DISKS[0]]]
            v1["Drives"] = [by_id[DISKS[1]], by_id[DISKS[2]]]
            with self.assertRaises(AnsibleFilterError):
                storage.plan(self.state)
            self.state = original
            controller = self.state["controllers"][0]
            v0, v1 = self.state["volumes"]
        self.rejects(lambda s: s["drives"][1].update(Id=s["drives"][0]["Id"]))
        self.rejects(lambda s: s["controllers"][0]["Drives"].append(
            copy.deepcopy(s["controllers"][0]["Drives"][0])))

    def test_pending_projection_keeps_metadata_fillers_and_live_echoes_quiet(self):
        v0, _ = self.exact_converged_volumes()
        location = v0["@odata.id"] + "/Settings"
        v0["@Redfish.Settings"] = settings(location)
        self.state["pending"][location] = copy.deepcopy(v0)
        self.state["pending"][SYSTEM + "/Settings"].update(
            Name="metadata-only", **{"@odata.etag": "metadata-only"})
        self.assertEqual(storage.pending_diagnostics(self.state), [])

    def test_pending_projection_identifies_nested_array_indices_without_values(self):
        current = self.state["controllers"][0]
        current["Configuration"] = [{"Password": "current-confidential"},
                                    {"Password": "unchanged-confidential"}]
        self.state["pending"][BASE + CTRL + "/Settings"]["Configuration"] = [
            {"Password": "pending-confidential"}, {"Password": "unchanged-confidential"}]
        report = storage.pending_diagnostics(self.state)
        self.assertEqual(report, [{
            "uri": BASE + CTRL + "/Settings", "path": "/Configuration/0/Password",
            "reason": "value_mismatch",
            "pending": {"type": "string", "empty": False},
            "current": {"type": "string", "empty": False},
        }])
        self.assertNotIn("confidential", json.dumps(report))
        self.assertEqual(storage.pending_resource_diagnostics(
            current, self.state["pending"][BASE + CTRL + "/Settings"]), report)
        with self.assertRaises(AnsibleFilterError):
            storage.plan(self.state)
        self.state["pending"][BASE + CTRL + "/Settings"]["Configuration"].pop()
        self.assertIn("/Configuration/1", [item["path"] for item in storage.pending_diagnostics(self.state)])

    def test_pending_projection_reports_unknown_empty_fields_without_accepting_them(self):
        for value, kind in ((None, "null"), ({}, "object"), ([], "array"), ("", "string")):
            with self.subTest(kind=kind):
                self.state["pending"][SYSTEM + "/Settings"]["Boot"]["Unknown"] = value
                report = storage.pending_diagnostics(self.state)
                self.assertEqual(len(report), 1)
                self.assertEqual(report[0]["path"], "/Boot/Unknown")
                self.assertEqual(report[0]["reason"], "unknown_property")
                self.assertEqual(report[0]["pending"]["type"], kind)
                self.assertEqual(report[0]["current"], {"type": "missing"})
                with self.assertRaises(AnsibleFilterError):
                    storage.plan(self.state)

    def test_pending_projection_refuses_unvalidated_resource_uri(self):
        invalid = "https://untrusted.invalid/secret"
        self.state["bios"]["@Redfish.Settings"] = settings(invalid)
        self.state["pending"][invalid] = self.state["pending"].pop(SYSTEM + "/Bios/Settings")
        with self.assertRaises(AnsibleFilterError):
            storage.pending_diagnostics(self.state)

    def test_truncated_controller_drive_volume_and_job_inventory_is_never_empty_proof(self):
        for mutate in (
            lambda s: s["storage_collection"].update({"Members@odata.count": 2}),
            lambda s: s["storage_collection"].update({"Members@odata.nextLink": BASE + "?page=2"}),
            lambda s: s["controllers"][0].update({"Drives@odata.count": 4}),
            lambda s: s["controllers"][0].update({"Drives@odata.nextLink": BASE + "Drives?page=2"}),
            lambda s: s["volume_collections"][0].update({"Members@odata.count": 1}),
            lambda s: s["volume_collections"][0].update({"Members@odata.nextLink": BASE + CTRL + "/Volumes?page=2"}),
        ):
            with self.subTest(mutate=mutate):
                self.rejects(mutate, "apply", True)
        self.exact_converged_volumes()
        self.rejects(lambda s: s["volumes"][1].update({"Drives@odata.count": 3}))
        self.rejects(lambda s: s["volumes"][1].update({"Drives@odata.nextLink": BASE + "Drives?page=2"}))

    def test_real_templar_wrappers_preserve_fillers_sizes_counts_echoes_and_jobs(self):
        self.state["system"]["Boot"]["BootOrder"] = ["Boot0001"]
        self.state["controllers"][0]["Drives@odata.count"] = 3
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
            return storage.plan(state, "apply", True, "converged_3ssd")

        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    v0, _ = self.exact_converged_volumes()
                    pending_uri = v0["@odata.id"] + "/Settings"
                    v0["@Redfish.Settings"] = settings(pending_uri)
                    self.state["pending"][pending_uri] = copy.deepcopy(v0)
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

    def test_plan_diagnostics_reports_safe_membership_and_malformed_state(self):
        self.assertEqual(storage.plan_diagnostics(self.state, "apply", True, "converged_3ssd"),
                         {"plan": storage.plan(self.state, "apply", True, "converged_3ssd"), "error": ""})
        self.state["drives"][0]["Id"] = "sensitive-sentinel"
        result = storage.plan_diagnostics(self.state)
        self.assertEqual(result, {"error": "H740P drive members do not match the selected storage profile bays"})
        self.assertNotIn("sensitive-sentinel", json.dumps(result))
        self.state["controllers"][0]["Drives"][0]["@odata.id"] = "sensitive-sentinel"
        result = storage.plan_diagnostics(self.state)
        self.assertEqual(result, {"error": "Controller drive links do not match discovered drive resources"})
        self.assertNotIn("sensitive-sentinel", json.dumps(result))
        result = storage.plan_diagnostics({"pending": "sensitive-sentinel"})
        self.assertEqual(result, {"error": "Pending settings discovery must be an object"})
        self.assertNotIn("sensitive-sentinel", json.dumps(result))
        result = storage.plan_diagnostics(self.state, "inspect", False, "sensitive-sentinel")
        self.assertEqual(result, {"error": "Unknown R640 H740P storage profile"})
        self.assertNotIn("sensitive-sentinel", json.dumps(result))

    def test_plan_diagnostics_reports_collection_and_job_failures(self):
        self.state["storage_collection"]["Members@odata.count"] = 2
        self.assertIn("collection member count", storage.plan_diagnostics(self.state)["error"])
        self.state["storage_collection"]["Members@odata.count"] = 1
        self.add_job(JobState="Running")
        self.assertIn("Active or unknown jobs", storage.plan_diagnostics(self.state)["error"])


class StorageFailureTests(unittest.TestCase):
    def test_loop_projection_only_retains_safe_fields(self):
        result = {"results": [
            {"failed": True, "status": 400, "msg": "sensitive-sentinel",
             "json": {"error": {"@Message.ExtendedInfo": [
                 {"MessageId": "Base.1.12.GeneralError", "Message": "sensitive-sentinel"},
                 {"MessageId": "IDRAC.2.8.STOR006"},
                 {"MessageId": "sensitive-sentinel"}]},
                      "MessageId": "PR19", "Id": "JID_123", "JobState": "Failed",
                      "PercentComplete": 42, "secret": "sensitive-sentinel"}},
            {"failed": True, "status": -1, "url": "sensitive-sentinel"},
            {"failed": False, "status": 500},
            {"failed": True, "status": True},
        ]}
        self.assertEqual(storage.failure(result), [
            {"status": 400, "message_ids": ["PR19", "Base.1.12.GeneralError", "IDRAC.2.8.STOR006"],
             "job_id": "JID_123", "job_state": "Failed", "percent_complete": 42},
            {"status": -1, "classification": "transport_error"},
        ])
        self.assertNotIn("sensitive-sentinel", json.dumps(storage.failure(result)))

    def test_root_invalid_and_untrusted_fields_are_omitted(self):
        self.assertEqual(storage.failure({"status": 503, "json": {
            "MessageId": "https://secret", "Id": "JID_secret", "JobState": "secret",
            "PercentComplete": True}, "msg": "secret"}), [{"status": 503}])
        for result in (None, {}, {"status": None}, {"status": False}, {"status": 600},
                       {"results": "secret"}, {"results": [{"failed": True, "status": "500"}]}):
            self.assertEqual(storage.failure(result), [])


class StorageJobTests(unittest.TestCase):
    def test_each_local_job_family_returns_only_the_fixed_dell_job_uri(self):
        origin = "https://172.16.1.74"
        expected = {"id": "JID_123", "uri": JOB_BASE + "/JID_123"}
        for prefix in (
            JOB_BASE,
            "/redfish/v1/Managers/iDRAC.Embedded.1/Jobs",
            "/redfish/v1/TaskService/Tasks",
            "/redfish/v1/TaskService/TaskMonitors",
            "/redfish/v1/JobService/Jobs",
        ):
            for authority in ("", origin):
                location = authority + prefix + "/JID_123"
                with self.subTest(location=location):
                    self.assertEqual(storage.job_result(location, ["JID_122"], origin), expected)

    def test_location_cannot_supply_foreign_authorities_or_nonexact_job_paths(self):
        origin = "https://172.16.1.74"
        path = JOB_BASE + "/JID_123"
        for location in (
            None, "", {}, {"task": {"id": "JID_123", "uri": path}},
            "JID_123", "Jobs/JID_123", "//172.16.1.74" + path,
            "https://other" + path, origin + ".evil" + path,
            "http://172.16.1.74" + path, origin + ":443" + path,
            "https://172.16.1.74@other" + path,
            "https://user@172.16.1.74" + path,
            origin.upper() + path, origin + "/" + path,
            path + "/", path + "?query=1", path + "#fragment",
            path + "\r\n", " " + path, path + " ",
            JOB_BASE + "/JID_123/Settings", JOB_BASE + "/JID_123/../JID_124",
            JOB_BASE + "/%4aID_123", JOB_BASE + "/JID_", JOB_BASE + "/JID_abc",
            JOB_BASE + "/jid_123", JOB_BASE + "/JID_123%2f",
            "/redfish/v1/Managers/Other/Oem/Dell/Jobs/JID_123",
            "/redfish/v1/TaskService/Tasks/123",
            "/redfish/v1/Other/Jobs/JID_123",
        ):
            with self.subTest(location=location), self.assertRaises(AnsibleFilterError):
                storage.job_result(location, [], origin)

    def test_reused_job_ids_and_malformed_binding_inputs_are_rejected(self):
        path = JOB_BASE + "/JID_123"
        origin = "https://172.16.1.74"
        for location in (path, origin + path, "/redfish/v1/TaskService/Tasks/JID_123"):
            with self.subTest(location=location), self.assertRaises(AnsibleFilterError):
                storage.job_result(location, ["JID_123"], origin)
        for previous, authority in ((None, origin), ({}, origin), ([], None),
                                    ([], ""), ([], "http://172.16.1.74"),
                                    ([], origin + "/"), ([], origin + "?query"),
                                    ([], "https://user@172.16.1.74")):
            with self.subTest(previous=previous, origin=authority), self.assertRaises(AnsibleFilterError):
                storage.job_result(path, previous, authority)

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
        self.assertEqual(idrac_filters["idrac_path"](drive), drive)
        self.assertEqual(idrac_filters["idrac_member_links"]({"Members": [resource(drive), resource(volume)],
                                       "Members@odata.count": 2}), [drive, volume])
        for invalid in ("https://other/redfish/v1/Drives/1", "//other/redfish/v1/Drives/1",
                        "/redfish/v1/../Sessions", "/redfish/v1/Storage//Drives/1",
                        "/redfish/v1/Storage/%2e%2e/1", drive + "?q=1", drive + "\r\nX: evil",
                        drive + "\x00", "/redfish/v1/https://other/Drives/1"):
            with self.subTest(invalid=invalid), self.assertRaises(AnsibleFilterError):
                idrac_filters["idrac_path"](invalid)


if __name__ == "__main__":
    unittest.main()

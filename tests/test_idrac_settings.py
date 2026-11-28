"""Consumer-visible policy guards; synthetic documents and no device access."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/collections"))
from ansible_collections.kosmos.idrac.plugins.module_utils import policy as idrac
from ansible_collections.kosmos.idrac.plugins.module_utils.policy import PolicyError as AnsibleFilterError


class SettingsPolicyTests(unittest.TestCase):
    def setUp(self):
        self.desired = {
            "HttpDev1EnDis": "Enabled", "HddPlaceholder": "Enabled",
            "PxeDev1EnDis": "Disabled",
        }
        self.job = {
            "Id": "JID_123", "JobType": "BIOSConfiguration",
            "JobState": "Scheduled", "PercentComplete": 0,
            "Status": {"Health": "OK"},
        }
        self.state = {
            "system": {"Boot": {"BootOrder": ["Boot0001"],
                                  "BootSourceOverrideMode": "UEFI"}},
            "bios": {"Attributes": {"BootMode": "Uefi", "HttpDev1EnDis": "Disabled",
                                     "HddPlaceholder": "Disabled", "PxeDev1EnDis": "Enabled"}},
            "pending_bios": {"BootMode": "Uefi", **self.desired},
            "sources": {"Attributes": {}},
            "pending_sources": {"Attributes": {}},
            "pending_system": {"Boot": {"BootOrder": [], "BootSourceOverrideMode": "UEFI",
                                           "UefiTargetBootSourceOverride": None,
                                           "StopBootOnFault": None}, "AssetTag": None},
            "jobs": [copy.deepcopy(self.job)],
        }

    def adopt(self, job_id="JID_123"):
        return idrac.settings_guard(self.state, self.desired, "bios", job_id)

    def test_exact_scheduled_adoption_accepts_only_owned_pending_values(self):
        original = copy.deepcopy(self.state)
        self.assertTrue(self.adopt())
        self.assertEqual(self.state, original)
        self.assertEqual(idrac.settings_diff(self.state["bios"]["Attributes"], self.desired),
                         self.desired)
        self.assertFalse(idrac.settings_converged(self.state, self.desired, "bios"))

    def test_existing_job_never_grants_generic_active_job_permission(self):
        for job_id in ("", "JID_124", "JID_123/other", "123"):
            with self.subTest(job_id=job_id), self.assertRaises(AnsibleFilterError):
                self.adopt(job_id)

    def test_second_active_job_and_reused_wrong_job_fail_closed(self):
        for mutation in (
            lambda s: s["jobs"].append({**self.job, "Id": "JID_124"}),
            lambda s: s["jobs"][0].update(JobType="FirmwareUpdate"),
            lambda s: s["jobs"][0].update(TargetSettingsURI="/redfish/v1/Managers/other/Settings"),
            lambda s: s["jobs"][0].update(JobState="Unknown"),
        ):
            with self.subTest(mutation=mutation):
                self.setUp()
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    self.adopt()

    def test_unrelated_pending_work_is_never_adopted_or_cleared(self):
        for mutation in (
            lambda s: s["pending_bios"].update(ProcVirtualization="Enabled"),
            lambda s: s["pending_bios"].update(HttpDev1EnDis="Disabled"),
            lambda s: s["pending_bios"].pop("HddPlaceholder"),
            lambda s: s["pending_sources"].update(Attributes={"Other": "value"}),
            lambda s: s["pending_system"].update(AssetTag="other"),
            lambda s: s["pending_system"]["Boot"].update(BootSourceOverrideTarget="Pxe"),
            lambda s: s["bios"].update(ResetBiosToDefaultsPending=True),
        ):
            with self.subTest(mutation=mutation):
                self.setUp()
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    self.adopt()

    def test_matching_current_values_are_not_converged_with_pending_work(self):
        self.state["bios"]["Attributes"].update(self.desired)
        self.assertFalse(idrac.settings_converged(self.state, self.desired, "bios"))
        with self.assertRaises(AnsibleFilterError):
            self.adopt()
        self.state["pending_bios"] = {}
        self.state["jobs"][0].update(JobState="Completed", PercentComplete=100)
        self.assertTrue(idrac.settings_converged(self.state, self.desired, "bios"))
        self.assertEqual(idrac.settings_diff(self.state["bios"]["Attributes"], self.desired), {})

    def test_starting_job_is_owned_but_not_reset_ready(self):
        self.job["JobState"] = "Starting"
        self.assertTrue(idrac.settings_job(self.job, "JID_123", "owned"))
        self.assertFalse(idrac.settings_job(self.job, "JID_123", "ready"))
        self.job["JobState"] = "Scheduled"
        self.assertTrue(idrac.settings_job(self.job, "JID_123", "ready"))
        self.assertFalse(idrac.settings_job(self.job, "JID_123", "complete"))

    def test_completion_requires_exact_healthy_job_and_full_progress(self):
        self.job.update(JobState="Completed", PercentComplete=100)
        self.assertTrue(idrac.settings_job(self.job, "JID_123", "complete"))
        for updates in ({"JobState": "Failed"}, {"TaskStatus": "Critical"},
                        {"Status": {"Health": "Critical"}}, {"Id": "JID_456"}):
            with self.subTest(updates=updates), self.assertRaises(AnsibleFilterError):
                idrac.settings_job({**self.job, **updates}, "JID_123", "complete")
        self.assertFalse(idrac.settings_job({**self.job, "PercentComplete": 99},
                                           "JID_123", "complete"))

    def test_pending_work_without_an_exact_job_blocks_fresh_staging(self):
        self.state["jobs"] = []
        with self.assertRaises(AnsibleFilterError):
            self.adopt("")
        self.state["pending_bios"] = {}
        self.assertTrue(self.adopt(""))


    def test_order_adoption_requires_exact_reviewed_pending_order(self):
        desired = ["Boot0002", "Boot0001"]
        self.state["system"]["Boot"]["BootOrder"] = ["Boot0001", "Boot0002"]
        self.state["pending_bios"] = {}
        self.state["pending_system"]["Boot"]["BootOrder"] = desired
        self.assertTrue(idrac.settings_guard(self.state, desired, "order", "JID_123"))
        original = copy.deepcopy(self.state)
        for mutation in (
            lambda s: s["pending_system"]["Boot"].update(BootOrder=["Boot0002"]),
            lambda s: s["pending_bios"].update(HttpDev1EnDis="Enabled"),
            lambda s: s["jobs"][0].update(TargetSettingsURI="/redfish/v1/Systems/System.Embedded.1/Bios/Settings"),
        ):
            with self.subTest(mutation=mutation):
                self.state = copy.deepcopy(original)
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_guard(self.state, desired, "order", "JID_123")


    def test_order_pending_sequence_must_be_complete_and_change_only_indices(self):
        desired = ["Boot0002", "Boot0001"]
        self.state["system"]["Boot"]["BootOrder"] = ["Boot0001", "Boot0002"]
        self.state["pending_bios"] = {}
        live = [
            {"Name": "NonRAID.Integrated.1-1", "Id": "disk-1", "Index": 0, "Enabled": True},
            {"Name": "NonRAID.Integrated.1-1", "Id": "disk-2", "Index": 1, "Enabled": True},
        ]
        self.state["sources"]["Attributes"]["UefiBootSeq"] = live
        staged = [{**entry, "Index": 1 - entry["Index"]} for entry in live]
        self.state["pending_sources"]["Attributes"]["UefiBootSeq"] = staged
        self.assertTrue(idrac.settings_guard(self.state, desired, "order", "JID_123"))
        original = copy.deepcopy(staged)
        for mutation in (
            lambda seq: seq.pop(),
            lambda seq: seq[0].update(Index=0),
            lambda seq: seq[0].update(Enabled=False),
            lambda seq: seq[0].update(Id="foreign"),
            lambda seq: seq[0].update(Index=True),
            lambda seq: seq[0].update(Id=seq[1]["Id"]),
        ):
            with self.subTest(mutation=mutation):
                staged = copy.deepcopy(original)
                mutation(staged)
                self.state["pending_sources"]["Attributes"]["UefiBootSeq"] = staged
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_guard(self.state, desired, "order", "JID_123")


    def test_missing_module_job_echo_discovers_only_one_new_owned_job(self):
        previous = ["JID_100"]
        old = {**self.job, "Id": "JID_100", "JobState": "Completed"}
        self.assertEqual(idrac.new_settings_job([old], previous), "")
        starting = {**self.job, "JobState": "Starting"}
        self.assertEqual(idrac.new_settings_job([old, starting], previous), "JID_123")
        self.assertEqual(idrac.new_settings_job([old, starting], previous, "JID_123"), "JID_123")
        for jobs, returned in (
            ([old, starting], "JID_456"),
            ([{**old, "JobState": "Running"}, starting], ""),
            ([old, starting, {**starting, "Id": "JID_456"}], ""),
            ([old, {**starting, "JobType": "FirmwareUpdate"}], ""),
            ([old, {**starting, "JobState": "Failed"}], ""),
            ([old], "JID_100"),
        ):
            with self.subTest(jobs=jobs, returned=returned), self.assertRaises(AnsibleFilterError):
                idrac.new_settings_job(jobs, previous, returned)

    def test_order_discovery_accepts_only_verified_reboot_history(self):
        rid = "RID_123"
        history = {"Id": rid, "JobType": "RebootNoForce", "JobState": "RebootCompleted",
                   "PercentComplete": 100,
                   "@odata.id": "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/" + rid}
        starting = {**self.job, "JobState": "Starting"}
        for reboot_type in ("RebootNoForce", "RebootForce"):
            history["JobType"] = reboot_type
            with self.subTest(reboot_type=reboot_type):
                self.assertEqual(idrac.new_settings_job([history, starting], [rid]), self.job["Id"])
                for changes in ({"JobState": "Running"}, {"PercentComplete": 99},
                                {"JobType": "BIOSConfiguration"}):
                    with self.subTest(changes=changes), self.assertRaises(AnsibleFilterError):
                        idrac.new_settings_job([{**history, **changes}, starting], [rid])
                with self.assertRaises(AnsibleFilterError):
                    idrac.new_settings_job([history], [], rid)
                with self.assertRaises(AnsibleFilterError):
                    idrac.new_settings_job([history], [])
                self.state["jobs"] = [self.job, history]
                self.assertTrue(self.adopt())
                for changes in ({"JobState": "Running"}, {"PercentComplete": 100.0},
                                {"JobType": "BIOSConfiguration"}, {"@odata.id": "/wrong"}):
                    with self.subTest(guard_changes=changes), self.assertRaises(AnsibleFilterError):
                        self.state["jobs"][-1] = {**history, **changes}
                        self.adopt()

    def test_immediate_persistent_order_requires_clean_independent_actual_state(self):
        desired = ["Boot0002", "Boot0001"]
        self.state["system"]["Boot"]["BootOrder"] = desired
        self.state["pending_bios"] = {}
        self.state["jobs"] = []
        self.assertTrue(idrac.settings_converged(self.state, desired, "order"))
        self.state["pending_system"]["Boot"]["BootOrder"] = desired
        self.assertFalse(idrac.settings_converged(self.state, desired, "order"))
        self.state["pending_system"]["Boot"]["BootOrder"] = []
        self.state["jobs"] = [self.job]
        self.assertFalse(idrac.settings_converged(self.state, desired, "order"))


    def test_requeue_authorizes_only_exact_unchanged_scheduled_zero_progress_job(self):
        task = {"Id": "JID_123", "TaskState": "Starting", "TaskStatus": "OK",
                "PercentComplete": 0}
        self.assertTrue(idrac.settings_requeue(self.state, self.desired, "JID_123", task))
        original = copy.deepcopy(self.state)
        for update in ({"JobState": "Starting"}, {"PercentComplete": 1},
                       {"MessageId": "JCP999"}, {"JobType": "ImportConfiguration"}):
            with self.subTest(update=update):
                self.state = copy.deepcopy(original)
                self.state["jobs"][0].update(update)
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_requeue(self.state, self.desired, "JID_123", task)
        self.state = original
        for update in ({"Id": "JID_456"}, {"TaskState": "Running"},
                       {"TaskStatus": "Critical"}, {"PercentComplete": 1}):
            with self.subTest(update=update), self.assertRaises(AnsibleFilterError):
                idrac.settings_requeue(self.state, self.desired, "JID_123", {**task, **update})

    def test_after_requeue_never_accepts_foreign_or_changed_pending_values(self):
        previous = copy.deepcopy(self.state["pending_bios"])
        self.state["jobs"] = []
        self.assertTrue(idrac.settings_requeue_pending(self.state, self.desired, previous))
        self.state["pending_bios"] = {}
        self.assertTrue(idrac.settings_requeue_pending(self.state, self.desired, previous))
        original = copy.deepcopy(self.state)
        for mutation in (
            lambda s: s["pending_bios"].update(ProcVirtualization="Enabled"),
            lambda s: s["bios"]["Attributes"].update(HttpDev1EnDis="Enabled"),
            lambda s: s["jobs"].append(self.job),
            lambda s: s["pending_system"].update(AssetTag="other"),
        ):
            with self.subTest(mutation=mutation):
                self.state = copy.deepcopy(original)
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_requeue_pending(self.state, self.desired, previous)


    def test_scp_import_is_allowed_only_for_the_new_exact_payload_bound_job(self):
        self.state["jobs"][0].update(JobType="ImportConfiguration", JobState="Running",
                                     PercentComplete=20, Message="Paused, Waiting for Reboot")
        binding = {"job_id": "JID_123", "previous_job_ids": ["JID_100"],
                   "attributes": copy.deepcopy(self.desired)}
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", "JID_123", binding))
        self.state["pending_bios"] = {}
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", "JID_123", binding))
        with self.assertRaises(AnsibleFilterError):
            self.adopt()
        for updates in ({"job_id": "JID_456"}, {"previous_job_ids": ["JID_123"]},
                        {"attributes": {"HttpDev1EnDis": "Enabled"}},
                        {"attributes": {"BootMode": "Legacy"}}):
            with self.subTest(updates=updates), self.assertRaises(AnsibleFilterError):
                idrac.settings_guard(self.state, self.desired, "bios", "JID_123", {**binding, **updates})

    def test_scp_readiness_requires_documented_pause_not_running_or_scheduled_alone(self):
        binding = {"job_id": "JID_123", "previous_job_ids": [],
                   "attributes": copy.deepcopy(self.desired)}
        job = {**self.job, "JobType": "ImportConfiguration", "JobState": "Running",
               "PercentComplete": 20, "Message": "Paused, Waiting for Reboot"}
        self.assertTrue(idrac.settings_job(job, "JID_123", "ready", binding))
        self.assertTrue(idrac.settings_job({**job, "JobState": "Paused",
                                           "Message": "SYS001: PAUSED, WAITING FOR REBOOT (NoReboot)"},
                                          "JID_123", "ready", binding))
        self.assertFalse(idrac.settings_job({**job, "PercentComplete": 0}, "JID_123", "ready", binding))
        self.assertFalse(idrac.settings_job({**job, "Message": "Importing"}, "JID_123", "ready", binding))
        self.assertFalse(idrac.settings_job({**job, "JobState": "Scheduled", "PercentComplete": 0},
                                            "JID_123", "ready", binding))
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_job(job, "JID_123", "ready")
        self.assertTrue(idrac.settings_job({**job, "JobState": "Completed", "PercentComplete": 100},
                                           "JID_123", "complete", binding))

    def test_scp_sys296_firmware_job_is_ready_without_english_message(self):
        job_id = "JID_954280133774"
        task = {"Id": job_id, "TaskState": "Suspended", "TaskStatus": "OK",
                "PercentComplete": 20}
        job = {"Id": job_id, "JobType": "ImportConfiguration", "JobState": "Paused",
               "PercentComplete": 20, "MessageId": "SYS296",
               "Message": "No reboot Server Configuration Profile Import job scheduled, "
                          "Waiting for System Reboot to complete the operation."}
        binding = {"job_id": job_id, "previous_job_ids": [],
                   "attributes": copy.deepcopy(self.desired)}
        for message in (job["Message"], "En attente du redémarrage du système.", ""):
            with self.subTest(message=message):
                observed = {**job, "Message": message, "TaskStatus": task["TaskStatus"]}
                self.assertTrue(idrac.settings_job(observed, job_id, "ready", binding))
                self.assertFalse(idrac.settings_job(observed, job_id, "complete", binding))
        for updates in (
            {"PercentComplete": 19}, {"PercentComplete": 100},
            {"JobState": "New"}, {"JobState": "Completed"},
            {"JobState": "Running", "MessageId": "SYS297"},
            {"MessageId": "sys296"}, {"MessageId": "SYS296-other"},
            {"MessageId": None},
        ):
            with self.subTest(updates=updates):
                self.assertFalse(idrac.settings_job({**job, **updates}, job_id, "ready", binding))
        for updates in (
            {"Id": "JID_123"}, {"JobType": "BIOSConfiguration"},
            {"JobState": "Failed"}, {"Status": {"Health": "Critical"}},
            {"TaskStatus": "Critical"},
        ):
            with self.subTest(updates=updates), self.assertRaises(AnsibleFilterError):
                idrac.settings_job({**job, **updates}, job_id, "ready", binding)
        for updates in (
            {"job_id": "JID_123"}, {"previous_job_ids": [job_id]},
            {"attributes": {}}, {"attributes": {"BootMode": "Legacy"}},
        ):
            with self.subTest(updates=updates), self.assertRaises(AnsibleFilterError):
                idrac.settings_job(job, job_id, "ready", {**binding, **updates})
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_job(job, job_id, "ready")
        self.state["jobs"] = [job]
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", job_id, binding))
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_guard(self.state, self.desired, "bios", job_id,
                                 {**binding, "attributes": {"HttpDev1EnDis": "Enabled"}})


    def test_bound_bios_import_allows_only_neutral_oem_sequence_indices(self):
        job_id = "JID_954280133774"
        self.state["jobs"] = [{
            "Id": job_id, "JobType": "ImportConfiguration", "JobState": "Paused",
            "PercentComplete": 20, "MessageId": "SYS296",
        }]
        binding = {"job_id": job_id, "previous_job_ids": [],
                   "attributes": copy.deepcopy(self.desired)}
        self.state["system"]["Boot"]["BootOrder"] = []
        live = [{
            "Enabled": True,
            "Id": "BIOS.Setup.1-1#UefiBootSeq#NIC.HttpDevice.1-1#85d744a660ba16e9297ded6ec4a94ad5",
            "Index": 0, "Name": "NIC.HttpDevice.1-1",
        }]
        self.state["sources"]["Attributes"]["UefiBootSeq"] = live
        self.state["pending_sources"]["Attributes"]["UefiBootSeq"] = [
            {**live[0], "Index": 1},
        ]
        original = copy.deepcopy(self.state)
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", job_id, binding))
        self.assertEqual(self.state, original)
        for mutation in (
            lambda s: s["pending_sources"]["Attributes"]["UefiBootSeq"][0].update(Enabled=False),
            lambda s: s["pending_sources"]["Attributes"]["UefiBootSeq"][0].update(Id="foreign"),
            lambda s: s["pending_sources"]["Attributes"]["UefiBootSeq"][0].update(Name="other"),
            lambda s: s["pending_sources"]["Attributes"]["UefiBootSeq"].append(
                {"Name": "RAID.Integrated.1-1", "Id": "disk", "Index": 2, "Enabled": True}),
            lambda s: s["pending_sources"]["Attributes"].update(Other=[]),
            lambda s: s["pending_system"]["Boot"].update(BootOrder=["Boot0001"]),
            lambda s: s["pending_bios"].update(ProcVirtualization="Enabled"),
        ):
            with self.subTest(mutation=mutation):
                self.state = copy.deepcopy(original)
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_guard(self.state, self.desired, "bios", job_id, binding)
        for side in ("sources", "pending_sources"):
            for index in (-1, True, 1.0, "1", None):
                with self.subTest(side=side, index=index):
                    self.state = copy.deepcopy(original)
                    self.state[side]["Attributes"]["UefiBootSeq"][0]["Index"] = index
                    with self.assertRaises(AnsibleFilterError):
                        idrac.settings_guard(self.state, self.desired, "bios", job_id, binding)
        self.state = copy.deepcopy(original)
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_guard(self.state, self.desired, "bios", job_id)
        self.state["jobs"][0].update(JobType="BIOSConfiguration", JobState="Scheduled",
                                     PercentComplete=0)
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_guard(self.state, self.desired, "bios", job_id)

    def test_bound_bios_import_accepts_only_exact_boot_order_echo_with_neutral_oem(self):
        job_id = "JID_123"
        self.state["jobs"][0].update(JobType="ImportConfiguration", JobState="Paused",
                                     PercentComplete=20, MessageId="SYS296")
        binding = {"job_id": job_id, "previous_job_ids": [],
                   "attributes": copy.deepcopy(self.desired)}
        order = ["Boot0001", "Boot0002"]
        self.state["system"]["Boot"]["BootOrder"] = order.copy()
        self.state["pending_system"]["Boot"]["BootOrder"] = order.copy()
        live = [
            {"Name": "RAID.Integrated.1-1", "Id": "disk", "Index": 0, "Enabled": True},
            {"Name": "NIC.HttpDevice.1-1", "Id": "http", "Index": 1, "Enabled": True},
        ]
        self.state["sources"]["Attributes"]["UefiBootSeq"] = live
        self.state["pending_sources"]["Attributes"]["UefiBootSeq"] = [
            {**live[0], "Index": 3}, {**live[1], "Index": 8},
        ]
        original = copy.deepcopy(self.state)
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", job_id, binding))
        self.assertEqual(self.state, original)
        for mutation in (
            lambda s: s["pending_system"]["Boot"].update(BootOrder=["Boot0002", "Boot0001"]),
            lambda s: s["pending_system"]["Boot"].update(BootOrder=["Boot0001"]),
            lambda s: s["pending_system"]["Boot"].update(BootOrder=["Boot0001", "Boot0003"]),
            lambda s: s["system"]["Boot"].pop("BootOrder"),
            lambda s: s["system"]["Boot"].update(BootOrder=[]),
            lambda s: s["pending_sources"]["Attributes"].pop("UefiBootSeq"),
            lambda s: s["pending_sources"]["Attributes"].update(UefiBootSeq=[]),
            lambda s: s["pending_sources"]["Attributes"]["UefiBootSeq"][0].update(Enabled=False),
        ):
            with self.subTest(mutation=mutation):
                self.state = copy.deepcopy(original)
                mutation(self.state)
                with self.assertRaises(AnsibleFilterError):
                    idrac.settings_guard(self.state, self.desired, "bios", job_id, binding)
        self.state = copy.deepcopy(original)
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_guard(self.state, self.desired, "bios", job_id)

    def test_bound_bios_import_preserves_relative_oem_order_and_unique_entries(self):
        job_id = "JID_123"
        self.state["jobs"][0].update(JobType="ImportConfiguration", JobState="Paused",
                                     PercentComplete=20, MessageId="SYS296")
        binding = {"job_id": job_id, "previous_job_ids": [],
                   "attributes": copy.deepcopy(self.desired)}
        live = [
            {"Name": "RAID.Integrated.1-1", "Id": "disk", "Index": 0, "Enabled": True},
            {"Name": "NIC.HttpDevice.1-1", "Id": "http", "Index": 1, "Enabled": True},
        ]
        self.state["sources"]["Attributes"]["UefiBootSeq"] = live
        # List position is not firmware order; gaps and offsets are metadata only.
        staged = [{**live[1], "Index": 8}, {**live[0], "Index": 3}]
        self.state["pending_sources"]["Attributes"]["UefiBootSeq"] = staged
        self.assertTrue(idrac.settings_guard(self.state, self.desired, "bios", job_id, binding))
        original = copy.deepcopy(self.state)

        def reverse_order(sequence):
            indices = sorted(entry["Index"] for entry in sequence)
            for entry, index in zip(sorted(sequence, key=lambda entry: entry["Index"]),
                                    reversed(indices)):
                entry["Index"] = index

        for side in ("sources", "pending_sources"):
            for mutation in (
                reverse_order,
                lambda seq: seq[0].update(Index=seq[1]["Index"]),
                lambda seq: seq[0].update(Name=seq[1]["Name"]),
                lambda seq: seq.pop(),
            ):
                with self.subTest(side=side, mutation=mutation):
                    self.state = copy.deepcopy(original)
                    mutation(self.state[side]["Attributes"]["UefiBootSeq"])
                    with self.assertRaises(AnsibleFilterError):
                        idrac.settings_guard(self.state, self.desired, "bios", job_id, binding)


    def test_only_changed_owned_writable_registry_attributes_can_be_staged(self):
        bios = copy.deepcopy(self.state["bios"])
        bios["AttributeRegistry"] = "BiosAttributeRegistry.v1_0_0"
        registry = {"Id": bios["AttributeRegistry"], "RegistryEntries": {"Attributes": [
            {"AttributeName": key, "ReadOnly": False} for key in self.desired
        ] + [{"AttributeName": "HttpDev1Interface", "ReadOnly": True}]}}
        self.assertEqual(idrac.bios_stage_attributes(self.desired, bios, registry), self.desired)
        original = copy.deepcopy(registry)
        for flags in ({}, {"ReadOnly": True}, {"ReadOnly": "false"},
                      {"ReadOnly": False, "Readonly": True}):
            with self.subTest(flags=flags):
                registry = copy.deepcopy(original)
                registry["RegistryEntries"]["Attributes"][0] = {
                    "AttributeName": next(iter(self.desired)), **flags}
                with self.assertRaises(AnsibleFilterError):
                    idrac.bios_stage_attributes(self.desired, bios, registry)
        for mutation in (
            lambda r: r.update(Id="BiosAttributeRegistry.v9_0_0"),
            lambda r: r["RegistryEntries"]["Attributes"].pop(0),
            lambda r: r["RegistryEntries"]["Attributes"].append(r["RegistryEntries"]["Attributes"][0]),
            lambda r: r.update(RegistryEntries=None),
        ):
            with self.subTest(mutation=mutation):
                registry = copy.deepcopy(original)
                mutation(registry)
                with self.assertRaises(AnsibleFilterError):
                    idrac.bios_stage_attributes(self.desired, bios, registry)
        bios["Attributes"].update(self.desired)
        with self.assertRaises(AnsibleFilterError):
            idrac.bios_stage_attributes(self.desired, bios, original)
        bios["Attributes"]["Unowned"] = "old"
        original["RegistryEntries"]["Attributes"].append({"AttributeName": "Unowned", "ReadOnly": False})
        with self.assertRaises(AnsibleFilterError):
            idrac.bios_stage_attributes({"Unowned": "new"}, bios, original)


    def test_normal_maintenance_requires_disabled_override_without_changing_a_target(self):
        system = {"Boot": {"BootSourceOverrideMode": "UEFI",
                           "BootSourceOverrideEnabled": "Disabled",
                           "BootSourceOverrideTarget": "UefiHttp"}}
        original = copy.deepcopy(system)
        self.assertTrue(idrac.settings_override(system, False))
        self.assertEqual(system, original)
        for enabled, target in (("Once", "UefiHttp"), ("Once", "BiosSetup"),
                                ("Continuous", "UefiHttp"), ("Unknown", "None")):
            with self.subTest(enabled=enabled, target=target), self.assertRaises(AnsibleFilterError):
                idrac.settings_override({"Boot": {**system["Boot"],
                    "BootSourceOverrideEnabled": enabled, "BootSourceOverrideTarget": target}}, False)

    def test_http_enrollment_requires_explicit_boolean_and_exact_once_target_before_reset(self):
        system = {"Boot": {"BootSourceOverrideMode": "UEFI",
                           "BootSourceOverrideEnabled": "Disabled",
                           "BootSourceOverrideTarget": "None"}}
        self.assertTrue(idrac.settings_override(system, True, False))
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_override(system, True, True)
        system["Boot"].update(BootSourceOverrideEnabled="Once", BootSourceOverrideTarget="UefiHttp")
        self.assertTrue(idrac.settings_override(system, True, False))
        self.assertTrue(idrac.settings_override(system, True, True))
        for update in ({"BootSourceOverrideTarget": "BiosSetup"},
                       {"BootSourceOverrideEnabled": "Continuous"},
                       {"BootSourceOverrideMode": "Legacy"}):
            with self.subTest(update=update), self.assertRaises(AnsibleFilterError):
                idrac.settings_override({"Boot": {**system["Boot"], **update}}, True, True)
        with self.assertRaises(AnsibleFilterError):
            idrac.settings_override(system, "false", False)


class ReviewedOrderTests(unittest.TestCase):
    def setUp(self):
        self.nic = "NIC.Integrated.1-1-1"
        self.system = {"Boot": {"BootOrder": ["Boot0002", "Boot0001"]}}
        self.options = [
            {"BootOptionReference": "Boot0002", "DisplayName": "HTTP Device 1",
             "UefiDevicePath": "PciRoot(0)/MAC(123)/IPv4(0)",
             "RelatedItem": [{"@odata.id": "/redfish/v1/Systems/System.Embedded.1/EthernetInterfaces/" + self.nic}]},
            {"BootOptionReference": "Boot0001", "DisplayName": "Generic RAID HDD",
             "UefiDevicePath": "PciRoot(0)/HD(1,GPT,123)"},
        ]
        self.sources = {"Attributes": {"UefiBootSeq": [
            {"Name": name, "Id": "source#" + name + "#" + str(index),
             "Index": index, "Enabled": True}
            for index, name in enumerate(["NIC.HttpDevice.1-1", "RAID.Integrated.1-1"])
        ]}}

    def review(self, desired):
        return idrac.reviewed_order(desired, self.system, self.options, self.sources, self.nic)

    def test_reviewed_order_must_include_every_actual_id_exactly_once(self):
        desired = ["Boot0001", "Boot0002"]
        self.assertEqual(self.review(desired), desired)
        for invalid in ([], {}, None, ["Boot0001"], ["Boot0001", "Boot0003"],
                        ["Boot0001", "Boot0001"], ["Boot0002", "Boot0001"]):
            with self.subTest(invalid=invalid), self.assertRaises(AnsibleFilterError):
                self.review(invalid)

    def test_reviewed_file_cannot_bypass_foreign_nic_or_missing_records(self):
        self.options[0]["RelatedItem"][0]["@odata.id"] += "-foreign"
        with self.assertRaises(AnsibleFilterError):
            self.review(["Boot0001", "Boot0002"])
        self.setUp()
        self.options.pop()
        with self.assertRaises(AnsibleFilterError):
            self.review(["Boot0001", "Boot0002"])


if __name__ == "__main__":
    unittest.main()

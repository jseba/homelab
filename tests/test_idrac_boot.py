"""Synthetic tests for read-only Dell boot-order proposals; no device access."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/collections"))
from ansible_collections.kosmos.idrac.plugins.module_utils import policy as idrac
from ansible_collections.kosmos.idrac.plugins.module_utils.policy import PolicyError as AnsibleFilterError


class BootOrderTests(unittest.TestCase):
    def setUp(self):
        self.nic = "NIC.Integrated.1-1-1"
        self.system = {"Boot": {"BootOrder": [
            "Boot0001", "Boot0002", "Boot0003", "Boot0004", "Boot0005", "Boot0006",
        ]}}
        entries = [
            ("HTTP Device 1: Integrated NIC 1", "NIC.HttpDevice.1-1", "VenHw(http)"),
            ("Other A", "Other.A", "VenHw(a)"),
            ("Disk connected to back USB 2: Flash Disk", "Disk.USBRear.2", "USB(0x1,0x0)"),
            ("Generic RAID HDD", "RAID.Integrated.1-1", "VenHw(raid)"),
            ("Other B", "Other.B", "VenHw(b)"),
            ("NVMe namespace", "Other.Nvme", "PciRoot(0x0)/HD(1,GPT,synthetic)"),
        ]
        self.options = []
        self.sources = {"Attributes": {"UefiBootSeq": []}}
        for index, (name, fqdd, device_path) in enumerate(entries):
            ref = self.system["Boot"]["BootOrder"][index]
            self.options.append({"Id": ref, "BootOptionReference": ref,
                                 "DisplayName": name, "UefiDevicePath": device_path})
            self.sources["Attributes"]["UefiBootSeq"].append(
                {"Name": fqdd, "Id": "BIOS.Setup.1-1#UefiBootSeq#" + fqdd + "#synthetic",
                 "Index": index, "Enabled": True})
        self.options[0]["RelatedItem"] = [{"@odata.id":
            "/redfish/v1/Chassis/System.Embedded.1/NetworkAdapters/NIC.Integrated.1/"
            "NetworkDeviceFunctions/" + self.nic}]

    def propose(self, allow_diskless=False):
        return idrac.boot_order(
            self.system, self.options, self.sources, self.nic, allow_diskless)

    def test_shuffled_records_preserve_disks_and_all_remaining_entries(self):
        self.options.reverse()
        self.sources["Attributes"]["UefiBootSeq"].reverse()
        original = copy.deepcopy((self.system, self.options, self.sources))
        self.assertEqual(self.propose(), [
            "Boot0003", "Boot0004", "Boot0006", "Boot0001", "Boot0002", "Boot0005",
        ])
        self.assertEqual((self.system, self.options, self.sources), original)
        self.assertEqual(set(self.propose()), set(self.system["Boot"]["BootOrder"]))

    def test_disk_fqdd_families_and_hd_path(self):
        for fqdd in ("Disk.USBRear.2", "RAID.Integrated.1-1", "AHCI.Embedded.1-1", "NVMe.Embedded.1-1"):
            with self.subTest(fqdd=fqdd):
                self.sources["Attributes"]["UefiBootSeq"][2].update(
                    Name=fqdd, Id="BIOS.Setup.1-1#UefiBootSeq#" + fqdd + "#family-probe")
                self.assertEqual(self.propose()[0], "Boot0003")

    def stale_disk(self, index):
        fqdd = "Unknown.Unknown.%d-1" % index
        self.options[index].update(
            DisplayName="Unavailable: old Linux",
            UefiDevicePath="PciRoot(0x0)/HD(1,GPT,synthetic)",
            BootOptionEnabled=False)
        self.sources["Attributes"]["UefiBootSeq"][index].update(
            Name=fqdd, Id="BIOS.Setup.1-1#UefiBootSeq#" + fqdd + "#synthetic",
            Enabled=False)

    def test_unavailable_disks_remain_after_http_in_live_relative_order(self):
        self.stale_disk(1)
        self.stale_disk(4)
        original = copy.deepcopy((self.system, self.options, self.sources))
        self.assertEqual(self.propose(), [
            "Boot0003", "Boot0004", "Boot0006", "Boot0001", "Boot0002", "Boot0005",
        ])
        self.assertEqual((self.system, self.options, self.sources), original)
        self.keep_entries([1, 0, 4])
        with self.assertRaises(AnsibleFilterError):
            self.propose()
        self.assertEqual(self.propose(True), ["Boot0001", "Boot0002", "Boot0005"])

    def test_inconsistent_unavailable_disks_fail_closed(self):
        for mutation in (
            lambda option, entry: option.update(BootOptionEnabled=True),
            lambda option, entry: option.pop("BootOptionEnabled"),
            lambda option, entry: entry.update(Enabled=True),
            lambda option, entry: entry.pop("Enabled"),
            lambda option, entry: option.update(DisplayName="old Linux"),
            lambda option, entry: entry.update(
                Name="RAID.Integrated.1-1",
                Id="BIOS.Setup.1-1#UefiBootSeq#RAID.Integrated.1-1#synthetic"),
            lambda option, entry: (
                option.update(UefiDevicePath="VenHw(raid)"),
                entry.update(Name="RAID.Integrated.1-1",
                             Id="BIOS.Setup.1-1#UefiBootSeq#RAID.Integrated.1-1#synthetic")),
        ):
            self.setUp()
            self.stale_disk(1)
            mutation(self.options[1], self.sources["Attributes"]["UefiBootSeq"][1])
            for allow_diskless in (False, True):
                with self.subTest(mutation=mutation, allow_diskless=allow_diskless):
                    with self.assertRaises(AnsibleFilterError):
                        self.propose(allow_diskless)

    def test_redfish_disabled_actual_disk_fails_even_when_oem_enabled(self):
        self.options[2]["BootOptionEnabled"] = False
        for allow_diskless in (False, True):
            with self.assertRaises(AnsibleFilterError):
                self.propose(allow_diskless)

    def test_missing_and_duplicate_http_fail(self):
        for indices in ([0], [1]):
            with self.subTest(indices=indices):
                self.setUp()
                for index in indices:
                    name = "Other HTTP" if index == 0 else "HTTP Device 1: duplicate"
                    self.options[index]["DisplayName"] = name
                    if index == 1:
                        self.sources["Attributes"]["UefiBootSeq"][index].update(
                            Name="NIC.HttpDevice.1-1",
                            Id="BIOS.Setup.1-1#UefiBootSeq#NIC.HttpDevice.1-1#duplicate")
                    self.options[index]["RelatedItem"] = self.options[0]["RelatedItem"]
                for allow_diskless in (False, True):
                    with self.assertRaises(AnsibleFilterError):
                        self.propose(allow_diskless)

    def test_no_disk_or_placeholder_fails(self):
        for index in (2, 3, 5):
            fqdd = "Other." + str(index)
            self.sources["Attributes"]["UefiBootSeq"][index].update(
                Name=fqdd, Id="BIOS.Setup.1-1#UefiBootSeq#" + fqdd + "#synthetic")
            self.options[index]["UefiDevicePath"] = "VenHw(other)"
        with self.assertRaises(AnsibleFilterError):
            self.propose()

    def keep_entries(self, indices):
        self.system["Boot"]["BootOrder"] = [
            self.system["Boot"]["BootOrder"][index] for index in indices]
        self.options = [self.options[index] for index in indices]
        sequence = self.sources["Attributes"]["UefiBootSeq"]
        self.sources["Attributes"]["UefiBootSeq"] = [sequence[index] for index in indices]
        for index, entry in enumerate(self.sources["Attributes"]["UefiBootSeq"]):
            entry["Index"] = index

    def test_http_only_requires_explicit_diskless_opt_in(self):
        self.keep_entries([0])
        original = copy.deepcopy((self.system, self.options, self.sources))
        with self.assertRaises(AnsibleFilterError):
            idrac.boot_order(self.system, self.options, self.sources, self.nic)
        with self.assertRaises(AnsibleFilterError):
            self.propose(False)
        self.assertEqual(self.propose(True), ["Boot0001"])
        self.assertEqual((self.system, self.options, self.sources), original)

    def test_diskless_http_leads_without_dropping_other_entries(self):
        self.keep_entries([1, 0, 4])
        self.assertEqual(self.propose(True), ["Boot0001", "Boot0002", "Boot0005"])
        with self.assertRaises(AnsibleFilterError):
            self.propose()

    def test_diskless_opt_in_still_places_all_actual_disks_before_http(self):
        self.options.reverse()
        self.sources["Attributes"]["UefiBootSeq"].reverse()
        self.assertEqual(self.propose(True), [
            "Boot0003", "Boot0004", "Boot0006", "Boot0001", "Boot0002", "Boot0005",
        ])

    def test_diskless_opt_in_must_be_boolean(self):
        self.keep_entries([0])
        for value in ("true", "false", "", 1, 0, None, [], {}):
            with self.subTest(value=value), self.assertRaises(AnsibleFilterError):
                self.propose(value)

    def test_diskless_opt_in_rejects_invalid_live_records(self):
        for mutation in (
            lambda: self.options.clear(),
            lambda: self.system["Boot"]["BootOrder"].append("Boot0001"),
            lambda: self.options[0].__setitem__("BootOptionReference", "invented"),
            lambda: self.sources["Attributes"]["UefiBootSeq"][0].__setitem__("Index", 1),
            lambda: self.sources["Attributes"]["UefiBootSeq"][0].__setitem__("Enabled", False),
            lambda: self.sources["Attributes"]["UefiBootSeq"][0].__setitem__("Name", "Other"),
            lambda: self.options[0].__setitem__("RelatedItem", []),
            lambda: self.options[0]["RelatedItem"].append(
                copy.deepcopy(self.options[0]["RelatedItem"][0])),
        ):
            self.setUp()
            self.keep_entries([0])
            mutation()
            with self.assertRaises(AnsibleFilterError):
                self.propose(True)

    def test_duplicate_and_missing_boot_records_fail(self):
        for mutation in (
            lambda: self.system["Boot"]["BootOrder"].append("Boot0001"),
            lambda: self.options.pop(),
            lambda: self.options.__setitem__(1, copy.deepcopy(self.options[0])),
            lambda: self.sources["Attributes"]["UefiBootSeq"].pop(),
            lambda: self.options[0].__setitem__("BootOptionReference", "invented"),
            lambda: self.sources["Attributes"]["UefiBootSeq"][1].__setitem__("Id", self.nic),
        ):
            self.setUp()
            mutation()
            for allow_diskless in (False, True):
                with self.assertRaises(AnsibleFilterError):
                    self.propose(allow_diskless)

    def test_noncontiguous_duplicate_and_mismatched_indices_fail(self):
        for mutation in (
            lambda seq: seq[0].__setitem__("Index", 99),
            lambda seq: seq[0].__setitem__("Index", 1),
            lambda seq: seq[0].__setitem__("Index", True),
            lambda seq: seq[0].__setitem__("Name", "Not the boot option"),
            lambda seq: seq[0].__setitem__("BootOptionReference", "Bootffff"),
        ):
            self.setUp()
            mutation(self.sources["Attributes"]["UefiBootSeq"])
            for allow_diskless in (False, True):
                with self.assertRaises(AnsibleFilterError):
                    self.propose(allow_diskless)

    def test_wrong_missing_multiple_and_unsafe_nic_links_fail(self):
        correct = self.options[0]["RelatedItem"][0]
        wrong = {"@odata.id": correct["@odata.id"].replace("1-1-1", "2-1-1")}
        for links in ([], [wrong], [correct, wrong], [correct, correct],
                      [{"@odata.id": "https://other.example/redfish/v1/NIC"}]):
            self.options[0]["RelatedItem"] = links
            for allow_diskless in (False, True):
                with self.assertRaises(AnsibleFilterError):
                    self.propose(allow_diskless)


    def test_disabled_disk_or_http_and_null_documents_fail(self):
        for index in (0, 2):
            self.setUp()
            self.sources["Attributes"]["UefiBootSeq"][index]["Enabled"] = False
            for allow_diskless in (False, True):
                with self.assertRaises(AnsibleFilterError):
                    self.propose(allow_diskless)
        for system, sources in (
            ({"Boot": None}, self.sources),
            (self.system, {"Attributes": None}),
            ({"Boot": {"BootOrder": [None]}}, self.sources),
        ):
            for allow_diskless in (False, True):
                with self.assertRaises(AnsibleFilterError):
                    idrac.boot_order(system, self.options, sources, self.nic, allow_diskless)


if __name__ == "__main__":
    unittest.main()

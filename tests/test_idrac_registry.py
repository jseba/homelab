"""Deterministic regression for Dell's observed registry discovery shape."""
import copy
import importlib.util
from pathlib import Path
import unittest

from ansible.errors import AnsibleFilterError


spec = importlib.util.spec_from_file_location(
    "idrac_filters",
    Path(__file__).resolve().parents[1]
    / "ansible/roles/idrac/filter_plugins/idrac.py",
)
idrac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idrac)


class RegistryDiscoveryTests(unittest.TestCase):
    def setUp(self):
        # Only public identity/link fields mirror C0VTH63's actual response;
        # attribute values below are synthetic, never a production snapshot.
        self.identifier = "ManagerAttributeRegistry.v1_0_0"
        self.link = "/redfish/v1/Registries/ManagerAttributeRegistry"
        self.collection = {
            "Members": [
                {"@odata.id": "/redfish/v1/Registries/BaseMessages"},
                {"@odata.id": self.link},
            ]
        }
        self.metadata = {
            "Id": "ManagerAttributeRegistry",
            "Registry": "ManagerAttributeRegistry.1.0",
            "Location": [{
                "Language": "En",
                "Uri": self.link + "/ManagerAttributeRegistry.v1_0_0.json",
            }],
        }
        self.attributes = {
            "AttributeRegistry": self.identifier,
            "Attributes": dict(zip(idrac.BASELINE_KEYS, ["Test/Zone", True, "ntp.test", "", ""])),
        }
        self.document = {
            "Id": "OEMAttributeRegistry",
            "RegistryPrefix": "iDRAC",
            "RegistryVersion": "1.0.0",
            "RegistryEntries": {"Attributes": [
                {"AttributeName": key, "Readonly": False}
                for key in idrac.BASELINE_KEYS
            ]},
        }

    def test_observed_unversioned_metadata_and_short_registry_version(self):
        identifier = idrac.registry_id(self.attributes)
        self.assertEqual(idrac.registry_metadata_uri(self.collection, identifier), self.link)
        self.assertEqual(
            idrac.registry_uri(self.metadata, identifier),
            self.metadata["Location"][0]["Uri"],
        )
        selected = idrac.baseline(self.attributes, self.document)
        self.assertEqual(list(selected), sorted(idrac.BASELINE_KEYS))
        self.assertEqual(selected["Time.1.Timezone"], "Test/Zone")
        self.assertEqual(selected["NTPConfigGroup.1.NTPEnable"], "true")
        self.assertEqual(selected["NTPConfigGroup.1.NTP2"], "")

    def test_full_numeric_version_matching_not_string_prefixes(self):
        identifier = "ManagerAttributeRegistry.v1_12_3"
        link = "/redfish/v1/Registries/ManagerAttributeRegistry.1.12.3"
        collection = {"Members": [
            {"@odata.id": "/redfish/v1/Registries/ManagerAttributeRegistry.v1_1_0"},
            {"@odata.id": link},
        ]}
        self.assertEqual(idrac.registry_metadata_uri(collection, identifier), link)
        self.metadata.update(Id="ManagerAttributeRegistry.1.12.3", Registry="ManagerAttributeRegistry.1.12")
        self.assertEqual(idrac.registry_uri(self.metadata, identifier), self.metadata["Location"][0]["Uri"])
        self.attributes["AttributeRegistry"] = identifier
        self.document["RegistryVersion"] = "1.12.3"
        self.assertEqual(len(idrac.baseline(self.attributes, self.document)), 5)

    def test_missing_ambiguous_paginated_and_unsafe_collection_fail_closed(self):
        for collection in (
            {"Members": []},
            {"Members": [{"@odata.id": self.link + ".v1_1_0"}]},
            {"Members": [{"@odata.id": self.link}, {"@odata.id": self.link + ".v1_0_0"}]},
            {"Members": [{"@odata.id": self.link}, {"@odata.id": self.link}]},
            {"Members": [{"@odata.id": "https://other.test" + self.link}]},
            {"Members": [{"@odata.id": "/redfish/v1/../ManagerAttributeRegistry"}]},
            {"Members": [{"@odata.id": self.link}], "Members@odata.nextLink": "/redfish/v1/Registries?page=2"},
        ):
            with self.subTest(collection=collection), self.assertRaises(AnsibleFilterError):
                idrac.registry_metadata_uri(collection, self.identifier)

    def test_metadata_identity_and_version_must_match_advertisement(self):
        for key, value in (
            ("Id", "BiosAttributeRegistry"),
            ("Id", "ManagerAttributeRegistry.v1_1_0"),
            ("Registry", "ManagerAttributeRegistry.10.0"),
            ("Registry", "ManagerAttributeRegistry.1.1"),
            ("Registry", "ManagerAttributeRegistry.1.0.1"),
            ("Registry", "ManagerAttributeRegistry"),
        ):
            metadata = copy.deepcopy(self.metadata)
            metadata[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(AnsibleFilterError):
                idrac.registry_uri(metadata, self.identifier)

    def test_english_location_must_be_unique_and_local(self):
        for locations in (
            [],
            [{"Language": "fr", "Uri": self.link}],
            self.metadata["Location"] * 2,
            [{"Language": "en", "Uri": "https://other.test/registry.json"}],
            [{"Language": "en", "Uri": "/redfish/v1/../registry.json"}],
            [None],
        ):
            metadata = copy.deepcopy(self.metadata)
            metadata["Location"] = locations
            with self.subTest(locations=locations), self.assertRaises(AnsibleFilterError):
                idrac.registry_uri(metadata, self.identifier)

    def test_document_full_version_and_family_must_match(self):
        for key, value in (
            ("RegistryVersion", "1.0.1"),
            ("RegistryVersion", "1.0"),
            ("RegistryVersion", None),
            ("RegistryPrefix", "BIOS"),
        ):
            document = copy.deepcopy(self.document)
            document[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(AnsibleFilterError):
                idrac.baseline(self.attributes, document)

    def test_writability_spellings_require_explicit_unambiguous_false(self):
        for flags, writable in (
            ({"ReadOnly": False}, True),
            ({"Readonly": False}, True),
            ({"ReadOnly": False, "Readonly": False}, True),
            ({}, False),
            ({"Readonly": None}, False),
            ({"Readonly": 0}, False),
            ({"Readonly": "false"}, False),
            ({"ReadOnly": False, "Readonly": True}, False),
            ({"ReadOnly": True, "Readonly": False}, False),
        ):
            document = copy.deepcopy(self.document)
            for record in document["RegistryEntries"]["Attributes"]:
                del record["Readonly"]
                record.update(flags)
            with self.subTest(flags=flags):
                if writable:
                    self.assertEqual(len(idrac.baseline(self.attributes, document)), 5)
                else:
                    with self.assertRaises(AnsibleFilterError):
                        idrac.baseline(self.attributes, document)

    def test_each_required_attribute_must_exist_be_non_null_and_writable(self):
        for key in idrac.BASELINE_KEYS:
            for failure in ("missing", "null", "readonly", "unregistered", "duplicate"):
                attributes, document = copy.deepcopy(self.attributes), copy.deepcopy(self.document)
                records = document["RegistryEntries"]["Attributes"]
                record = next(entry for entry in records if entry["AttributeName"] == key)
                if failure == "missing":
                    del attributes["Attributes"][key]
                elif failure == "null":
                    attributes["Attributes"][key] = None
                elif failure == "readonly":
                    record["Readonly"] = True
                elif failure == "unregistered":
                    records.remove(record)
                else:
                    records.append(record.copy())
                with self.subTest(key=key, failure=failure), self.assertRaises(AnsibleFilterError):
                    idrac.baseline(attributes, document)


if __name__ == "__main__":
    unittest.main()

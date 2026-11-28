"""Bounded, credential-protected Redfish access for the settings workflow."""
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from ansible_collections.kosmos.idrac.plugins.module_utils import policy
from ansible_collections.kosmos.idrac.plugins.module_utils.redfish import DeviceError, MANAGER, SYSTEM, RedfishClient


def _require(condition):
    if not condition:
        raise DeviceError("iDRAC device or response validation failed")


def _jid(jid):
    _require(isinstance(jid, str) and re.fullmatch(r"JID_[0-9]+", jid) is not None)
    return jid


class SettingsDevice(RedfishClient):
    JOBS = MANAGER + "/Oem/Dell/Jobs"
    TASKS = "/redfish/v1/TaskService/Tasks"
    IMPORT = MANAGER + "/Actions/Oem/EID_674_Manager.ImportSystemConfiguration"

    def __init__(self, host, password, service_tag, uuid, nic, mac, validate_certs=True, ca_path=None,
                 model="R640"):
        super().__init__(host, password, validate_certs, ca_path)
        _require(all(policy.text(x) for x in (service_tag, uuid, nic, mac)))
        _require(re.fullmatch(r"[A-Za-z0-9_.:-]+", nic) is not None and ".." not in nic)
        _require(model in ("R640", "R740XD"))
        self._model = model
        self._service_tag = service_tag
        self._uuid = uuid
        self.nic = nic
        self._mac = mac
        self._interface_path = SYSTEM + "/EthernetInterfaces/" + nic

    def _location_jid(self, location, required):
        if not location:
            _require(not required)
            return ""
        _require(isinstance(location, str))
        parsed = urlsplit(location)
        if parsed.scheme or parsed.netloc:
            origin = urlsplit(self.origin)
            _require(parsed.scheme == "https" and parsed.hostname == origin.hostname
                     and parsed.port in (None, 443) and parsed.username is None and parsed.password is None)
        _require(not parsed.query and not parsed.fragment)
        path = policy.path(parsed.path)
        match = re.fullmatch(
            r"/redfish/v1/(?:Managers/iDRAC[.]Embedded[.]1/Oem/Dell/Jobs"
            r"|TaskService/(?:Tasks|TaskMonitors)|JobService/Jobs)/(JID_[0-9]+)", path)
        _require(match is not None)
        return match[1]

    def _identity(self, system):
        _require(isinstance(system, dict))
        sku = system.get("SKU")
        _require(isinstance(sku, str) and sku.casefold() == self._service_tag.casefold())
        _require(isinstance(system.get("Manufacturer"), str) and "dell" in system["Manufacturer"].casefold())
        actual_model = system.get("Model")
        if self._model == "R640":
            _require(actual_model == "PowerEdge R640")
        else:
            _require(isinstance(actual_model, str) and actual_model.casefold() == "poweredge r740xd")
        _require(isinstance(system.get("UUID"), str) and system["UUID"].casefold() == self._uuid.casefold())
        _require(system.get("PowerState") in ("On", "Off"))
        _require(isinstance(system.get("Boot"), dict) and system["Boot"].get("BootSourceOverrideMode") == "UEFI")
        if "@odata.id" in system:
            _require(policy.path(system["@odata.id"]) == SYSTEM)
        return system

    def read_system(self):
        return self._identity(self.get(SYSTEM))

    def _interface(self):
        interface = self.get(self._interface_path)
        _require(interface.get("Id") == self.nic)
        _require(isinstance(interface.get("MACAddress"), str) and interface["MACAddress"].casefold() == self._mac.casefold())
        return interface

    def observe(self):
        manager = self.get(MANAGER)
        _require(manager.get("Id") == "iDRAC.Embedded.1")
        _require(isinstance(manager.get("FirmwareVersion"), str) and re.match(r"^[67]\.", manager["FirmwareVersion"]) is not None)
        system = self.read_system()
        try:
            bios = self.get(system["Bios"])
            secure = self.get(system["SecureBoot"])
            option_links = policy.members(self.get(system["Boot"]["BootOptions"]))
            nic_links = policy.members(self.get(system["EthernetInterfaces"]))
            _require(nic_links.count(self._interface_path) == 1)
            interface = self._interface()
            _require(isinstance(bios.get("Attributes"), dict) and bios["Attributes"].get("BootMode") == "Uefi")
            _require(secure.get("SecureBootEnable") is False)
            options = [self.get(link) for link in option_links]
            pending_bios = self.get(bios["@Redfish.Settings"]["SettingsObject"])
            _require(isinstance(pending_bios.get("Attributes"), dict))
            sources = self.get(system["Links"]["Oem"]["Dell"]["DellBootSources"])
            pending_sources = self.get(sources["@Redfish.Settings"]["SettingsObject"])
            pending_system = self.get(system["@Redfish.Settings"]["SettingsObject"])
            jobs_path = policy.path(pending_bios["Oem"]["Dell"]["Jobs"])
            _require(jobs_path == self.JOBS)
            links = policy.members(self.get(jobs_path))
            for link in links:
                _require(link.startswith(self.JOBS + "/"))
                _require(re.fullmatch(r"(?:JID|RID)_[0-9]+", link[len(self.JOBS) + 1:]) is not None)
            jobs = [self.get(link) for link in links]
            for link, job in zip(links, jobs):
                _require(job.get("Id") == link.rsplit("/", 1)[-1])
        except (KeyError, TypeError):
            raise DeviceError("iDRAC response validation failed") from None
        return {"system": system, "bios": bios, "pending_bios": pending_bios["Attributes"],
                "sources": sources, "pending_sources": pending_sources, "pending_system": pending_system,
                "jobs": jobs, "options": options, "interface": interface}

    def bios_registry(self, bios):
        _require(isinstance(bios, dict) and isinstance(bios.get("AttributeRegistry"), str))
        identifier = bios["AttributeRegistry"]
        _require(re.fullmatch(r"BiosAttributeRegistry\.v[0-9]+_[0-9]+_[0-9]+", identifier) is not None)
        metadata = [self.get(link) for link in policy.members(self.get("/redfish/v1/Registries"))]
        matches = [doc for doc in metadata if isinstance(doc.get("Registry"), str)
                   and re.match(r"^BiosAttributeRegistry(?:[.]?v?[0-9]|$)", doc["Registry"])]
        _require(len(matches) == 1)
        locations = matches[0].get("Location")
        _require(isinstance(locations, list) and all(isinstance(item, dict) for item in locations))
        english = [item for item in locations if item.get("Language") == "en"]
        _require(len(english) == 1)
        uri = policy.path(english[0].get("Uri"))
        metadata_id = matches[0].get("Id")
        # Dell can advertise generic metadata for its live, versioned BIOS registry.
        _require(metadata_id == identifier or
                 (metadata_id == "BiosAttributeRegistry.v1_0_0" and uri == SYSTEM + "/Bios/BiosRegistry"))
        registry = self.get(uri)
        entries = registry.get("RegistryEntries")
        _require(registry.get("Id") == identifier and isinstance(entries, dict)
                 and isinstance(entries.get("Attributes"), list) and bool(entries["Attributes"]))
        return registry

    def get_job(self, jid, missing_ok=False):
        body, _, status = self.request("GET", self.JOBS + "/" + _jid(jid), missing_ok=missing_ok)
        if status == 404:
            return None
        _require(isinstance(body, dict))
        return body

    def get_task(self, jid):
        return self.get(self.TASKS + "/" + _jid(jid), statuses=(200, 202))

    def arm_http(self):
        _require(self._model == "R640")
        system = self.read_system()
        self._interface()
        boot = system["Boot"]
        _require("UefiHttp" in boot.get("BootSourceOverrideTarget@Redfish.AllowableValues", []))
        if boot.get("BootSourceOverrideEnabled") == "Once" and boot.get("BootSourceOverrideTarget") == "UefiHttp":
            return False
        _require(boot.get("BootSourceOverrideEnabled") == "Disabled")
        self.request("PATCH", SYSTEM, {"Boot": {"BootSourceOverrideEnabled": "Once", "BootSourceOverrideTarget": "UefiHttp"}}, statuses=(200, 202, 204))
        boot = self.read_system()["Boot"]
        _require(boot.get("BootSourceOverrideEnabled") == "Once" and boot.get("BootSourceOverrideTarget") == "UefiHttp")
        return True

    def stage_bios(self, changes):
        _require(isinstance(changes, dict) and bool(changes))
        root = ElementTree.Element("SystemConfiguration", {"ServiceTag": self._service_tag})
        component = ElementTree.SubElement(root, "Component", {"FQDD": "BIOS.Setup.1-1"})
        for key, value in changes.items():
            _require(isinstance(key, str) and bool(key) and isinstance(value, str))
            ElementTree.SubElement(component, "Attribute", {"Name": key}).text = value
        xml = ElementTree.tostring(root, encoding="unicode", short_empty_elements=False)
        payload = {"ShutdownType": "NoReboot", "EndHostPowerState": "On", "ShareParameters": {"Target": ["BIOS"]},
                   "TimeToWait": 300, "ImportBuffer": xml}
        _, location, _ = self.request("POST", self.IMPORT, payload, statuses=(202,))
        return self._location_jid(location, True)

    def stage_order(self, order):
        _require(isinstance(order, list) and bool(order) and all(isinstance(item, str) and item for item in order))
        _require(len(order) == len(set(order)))
        _, location, _ = self.request("PATCH", SYSTEM, {"Boot": {"BootOrder": order}}, statuses=(200, 202, 204))
        return self._location_jid(location, False)

    def delete_job(self, jid):
        _jid(jid)
        manager = self.get(MANAGER)
        try:
            service = self.get(manager["Links"]["Oem"]["Dell"]["DellJobService"])
            action = policy.path(service["Actions"]["#DellJobService.DeleteJobQueue"]["target"])
        except (KeyError, TypeError):
            raise DeviceError("iDRAC response validation failed") from None
        self.request("POST", action, {"JobID": jid}, statuses=(200, 202, 204))

    def reset(self, reset_type):
        _require(reset_type in ("GracefulRestart", "ForceRestart"))
        system = self.read_system()
        try:
            _require(system["Id"] == "System.Embedded.1" and policy.path(system) == SYSTEM)
            _require(re.fullmatch(r"#ComputerSystem[.]v[0-9_]+[.]ComputerSystem", system["@odata.type"]) is not None)
            action = system["Actions"]["#ComputerSystem.Reset"]
            target = policy.path(action["target"])
            _require(target == SYSTEM + "/Actions/ComputerSystem.Reset")
            _require(system["PowerState"] == "On" and reset_type in action["ResetType@Redfish.AllowableValues"])
        except (KeyError, TypeError):
            raise DeviceError("iDRAC response validation failed") from None
        self.request("POST", target, {"ResetType": reset_type}, statuses=(200, 202, 204))

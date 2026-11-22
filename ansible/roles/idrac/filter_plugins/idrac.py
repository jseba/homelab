"""Small, fail-closed validators for the controller-only iDRAC role.

Never include inputs in exceptions: callers may contain credential-bearing data.
All network reads remain ansible.builtin.uri tasks, and all account writes remain
pinned dellemc.openmanage.idrac_user tasks.
"""
import ipaddress
import re
from collections.abc import Mapping

from ansible.errors import AnsibleFilterError


BASELINE_KEYS = (
    "Time.1.Timezone",
    "NTPConfigGroup.1.NTPEnable",
    "NTPConfigGroup.1.NTP1",
    "NTPConfigGroup.1.NTP2",
    "NTPConfigGroup.1.NTP3",
)
ROLES = {"Administrator", "Operator", "ReadOnly", "None"}


def require(condition):
    if not condition:
        raise AnsibleFilterError("iDRAC contract or response validation failed")


def text(value):
    return isinstance(value, str) and bool(value)


def path(value):
    if isinstance(value, Mapping):
        value = value.get("@odata.id")
    require(isinstance(value, str))
    # Advertised links must not send Basic credentials to another authority.
    require(re.fullmatch(r"/redfish/v1/[A-Za-z0-9_./-]+", value) is not None)
    require(".." not in value and "//" not in value)
    return value


def preflight(hostnames, hostvars, credentials, host, users, resets, baseline, bootstrap):
    require(isinstance(bootstrap, bool) or
            (isinstance(bootstrap, str) and bootstrap.lower() in ("true", "false")))
    require(isinstance(hostnames, (list, tuple)) and bool(hostnames))
    ips, macs = set(), set()
    for name in hostnames:
        require(isinstance(name, str) and re.fullmatch(r"idrac-[A-Za-z0-9]{7}", name))
        entry = hostvars[name]
        address = str(ipaddress.IPv4Address(entry["ansible_host"]))
        mac = entry["idrac_mac"].lower()
        require(re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac))
        require(address not in ips and mac not in macs)
        require(entry["idrac_model"] in ("R640", "R740XD"))
        require(isinstance(entry["idrac_validate_certs"], bool))
        require(entry["idrac_admin_user"] == "automation")
        ips.add(address)
        macs.add(mac)
    require(isinstance(credentials, Mapping) and host in credentials)
    secret = credentials[host]
    require(isinstance(secret, Mapping) and text(secret.get("admin_password")))
    if baseline:
        return True
    require(text(secret.get("root_recovery_password")))
    require(secret["admin_password"] != secret["root_recovery_password"])
    require(isinstance(secret.get("user_passwords"), Mapping))
    require(isinstance(users, Mapping) and isinstance(resets, list))
    require(all(isinstance(name, str) for name in resets))
    require(len(resets) == len(set(resets)))
    for name, entry in users.items():
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,16}", name))
        require(name.casefold() not in ("root", "automation"))
        require(isinstance(entry, Mapping))
        require(set(entry) <= {"state", "privilege", "enabled"})
        require(entry.get("state", "present") in ("present", "absent"))
        require(entry.get("privilege", "ReadOnly") in ROLES)
        require(isinstance(entry.get("enabled", True), bool))
    require(len({name.casefold() for name in users}) == len(users))
    for name in resets:
        require(name.casefold() not in ("root", "automation"))
        require(name in users and users[name].get("state", "present") == "present")
    return True


def manager(response, allow_rejected=False):
    require(isinstance(response, Mapping))
    status = response.get("status")
    if allow_rejected and status == 401:
        return True
    require(status == 200)
    body = response.get("json")
    require(isinstance(body, Mapping) and body.get("Id") == "iDRAC.Embedded.1")
    require(text(body.get("FirmwareVersion")))
    require(re.match(r"^[67]\.", body["FirmwareVersion"]) is not None)
    return True


def identity(response, hostname):
    require(response.get("status") == 200)
    body = response.get("json")
    require(isinstance(body, Mapping))
    require(isinstance(body.get("SKU"), str) and body["SKU"].casefold() == hostname[6:].casefold())
    require(isinstance(body.get("Manufacturer"), str) and "dell" in body["Manufacturer"].casefold())
    return True


def members(body):
    require(isinstance(body, Mapping) and isinstance(body.get("Members"), list))
    require(not body.get("Members@odata.nextLink") and not body.get("@odata.nextLink"))
    links = [path(member) for member in body["Members"]]
    require(len(links) == len(set(links)))
    require(body.get("Members@odata.count", len(links)) == len(links))
    return links


def accounts(results):
    require(isinstance(results, list))
    entries, names = [], set()
    for result in results:
        require(result.get("status") == 200 and isinstance(result.get("json"), Mapping))
        entry = result["json"]
        require(isinstance(entry.get("UserName"), str))
        require(isinstance(entry.get("Enabled"), bool))
        require(isinstance(entry.get("RoleId"), str))
        if entry["UserName"]:
            require(entry["UserName"].casefold() not in names)
            names.add(entry["UserName"].casefold())
            entries.append(entry)
    return entries


def account(entries, name):
    matches = [entry for entry in entries if entry["UserName"].casefold() == name.casefold()]
    require(len(matches) <= 1)
    return matches[0] if matches else {}


def account_matches(entries, name, state="present", role="Administrator", enabled=True):
    entry = account(entries, name)
    if state == "absent":
        return not entry
    return bool(entry) and entry["UserName"] == name and entry["RoleId"] == role and entry["Enabled"] is enabled


def passwords_ready(entries, users, resets, passwords):
    for name in ("root", "automation", *users):
        existing = account(entries, name)
        require(not existing or existing["UserName"] == name)
    for name, entry in users.items():
        if entry.get("state", "present") == "present" and (not account(entries, name) or name in resets):
            require(text(passwords.get(name)))
    return True


def _registry_version(identifier):
    require(isinstance(identifier, str))
    match = re.fullmatch(
        r"ManagerAttributeRegistry(?:\.v?(\d+)[._](\d+)(?:[._](\d+))?)?",
        identifier,
    )
    require(match is not None)
    return tuple(int(part) for part in match.groups() if part is not None)


def registry_id(body):
    require(isinstance(body, Mapping))
    identifier = body.get("AttributeRegistry")
    require(len(_registry_version(identifier)) == 3)
    return identifier


def registry_metadata_uri(body, identifier):
    version = _registry_version(identifier)
    require(len(version) == 3)
    candidates = []
    for link in members(body):
        name = link.rsplit("/", 1)[-1]
        if name == "ManagerAttributeRegistry" or name.startswith("ManagerAttributeRegistry."):
            if _registry_version(name) in ((), version):
                candidates.append(link)
    require(len(candidates) == 1)
    return candidates[0]


def registry_uri(body, identifier):
    require(isinstance(body, Mapping))
    version = _registry_version(identifier)
    require(len(version) == 3)
    require(_registry_version(body.get("Id")) in ((), version))
    # Redfish metadata identifies major/minor; Dell's advertised identifier
    # and the registry document carry the full major/minor/errata version.
    metadata_version = _registry_version(body.get("Registry"))
    require(len(metadata_version) in (2, 3))
    require(metadata_version == version[:len(metadata_version)])
    require(isinstance(body.get("Location"), list))
    locations = body["Location"]
    require(all(isinstance(entry, Mapping) for entry in locations))
    english = [
        entry for entry in locations
        if isinstance(entry.get("Language"), str)
        and entry["Language"].lower() in ("en", "en-us")
    ]
    require(len(english) == 1)
    return path(english[0].get("Uri"))


def baseline(attributes_body, registry_body):
    require(isinstance(attributes_body, Mapping) and isinstance(registry_body, Mapping))
    version = _registry_version(registry_id(attributes_body))
    document_version = registry_body.get("RegistryVersion")
    require(isinstance(document_version, str))
    require(re.fullmatch(r"\d+\.\d+\.\d+", document_version) is not None)
    require(tuple(int(part) for part in document_version.split(".")) == version)
    require(registry_body.get("RegistryPrefix") == "iDRAC")
    values = attributes_body.get("Attributes")
    records = registry_body.get("RegistryEntries", {}).get("Attributes")
    require(isinstance(values, Mapping) and isinstance(records, list))
    selected = {}
    for key in BASELINE_KEYS:
        require(key in values and values[key] is not None)
        matches = [entry for entry in records if entry.get("AttributeName") == key]
        require(len(matches) == 1)
        # Dell's OEM registry spells this Readonly; standard registries use
        # ReadOnly. Missing or conflicting flags must never imply writable.
        readonly = [matches[0][name] for name in ("ReadOnly", "Readonly") if name in matches[0]]
        require(readonly and all(flag is False for flag in readonly))
        value = values[key]
        require(isinstance(value, (str, int, float, bool)))
        selected[key] = str(value).lower() if isinstance(value, bool) else str(value)
    return dict(sorted(selected.items()))


def boot_order(system, options, sources, nic, allow_diskless=False):
    """Propose a complete disk-before-HTTP order from reconciled live records.

    Dell's OEM names and FQDDs supply the classification; BootOptionReference
    supplies the only IDs we return. Neither labels nor indices fabricate IDs.

    Explicit diskless enrollment permits HTTP first only when no disk boot entry
    exists. Newly enumerated disks require rediscovery and reviewed reordering.
    """
    require(isinstance(allow_diskless, bool))
    require(isinstance(system, Mapping) and isinstance(sources, Mapping))
    require(isinstance(nic, str) and re.fullmatch(r"NIC\.[A-Za-z0-9_.-]+", nic))
    require(isinstance(system.get("Boot"), Mapping))
    order = system.get("Boot", {}).get("BootOrder")
    require(isinstance(order, list) and bool(order))
    require(all(isinstance(ref, str) and re.fullmatch(r"Boot[0-9A-Fa-f]{4}", ref)
                for ref in order))
    require(len(order) == len(set(order)))
    require(isinstance(options, list) and len(options) == len(order))
    records = {}
    for option in options:
        require(isinstance(option, Mapping))
        ref = option.get("BootOptionReference")
        require(ref in order and ref not in records)
        require(text(option.get("DisplayName")) and text(option.get("UefiDevicePath")))
        require(option.get("Id", ref) == ref)
        records[ref] = option
    attributes = sources.get("Attributes", {})
    require(isinstance(attributes, Mapping))
    sequence = sources.get("UefiBootSeq", attributes.get("UefiBootSeq"))
    require(isinstance(sequence, list) and len(sequence) == len(order))
    indexed = {}
    for entry in sequence:
        require(isinstance(entry, Mapping))
        index = entry.get("Index")
        require(isinstance(index, int) and not isinstance(index, bool))
        require(index not in indexed and text(entry.get("Id")) and text(entry.get("Name")))
        indexed[index] = entry
    require(set(indexed) == set(range(len(order))))
    require(len({entry["Id"] for entry in sequence}) == len(order))
    disks, http = [], []
    for index, ref in enumerate(order):
        option, entry = records[ref], indexed[index]
        fqdd = entry["Name"]
        require(entry["Id"].split("#")[-2:-1] == [fqdd])
        if "BootOptionReference" in entry:
            require(entry["BootOptionReference"] == ref)
        name = option["DisplayName"]
        require(bool(re.match(r"^HTTP Device 1(?:\s|:|$)", name, re.I))
                == (fqdd == "NIC.HttpDevice.1-1"))
        if re.match(r"^(?:Disk|RAID|AHCI|NVMe)\.", fqdd, re.I) or re.search(
                r"(?:^|/)HD\(", option["UefiDevicePath"], re.I):
            disks.append(ref)
            require(entry.get("Enabled") is True)
        if re.match(r"^HTTP Device 1(?:\s|:|$)", name, re.I):
            require(entry.get("Enabled") is True)
            related = option.get("RelatedItem", [])
            require(isinstance(related, list))
            associations = [path(item).rsplit("/", 1)[-1] for item in related]
            nic_associations = [value for value in associations if value.startswith("NIC.")]
            require(nic_associations == [nic])
            require(fqdd == "NIC.HttpDevice.1-1")
            http.append(ref)
    require((bool(disks) or allow_diskless) and len(http) == 1 and http[0] not in disks)
    # Preserve each class's live relative order, including USB disks and all
    # remaining entries. HTTP follows disks, or leads explicit diskless enrollment.
    return disks + http + [ref for ref in order if ref not in disks and ref not in http]


class FilterModule:
    def filters(self):
        return {
            "idrac_preflight": preflight,
            "idrac_path": path,
            "idrac_manager_valid": manager,
            "idrac_identity_valid": identity,
            "idrac_member_links": members,
            "idrac_accounts": accounts,
            "idrac_account": account,
            "idrac_account_matches": account_matches,
            "idrac_passwords_ready": passwords_ready,
            "idrac_registry_id": registry_id,
            "idrac_registry_metadata_uri": registry_metadata_uri,
            "idrac_registry_uri": registry_uri,
            "idrac_baseline": baseline,
            "idrac_boot_order": boot_order,
        }

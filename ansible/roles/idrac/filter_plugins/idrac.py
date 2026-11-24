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
    require(re.fullmatch(r"/redfish/v1/[A-Za-z0-9_./:-]+", value) is not None)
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


def settings_diff(current, desired):
    """Return only explicitly owned BIOS values that differ from live firmware."""
    require(isinstance(current, Mapping) and isinstance(desired, Mapping) and bool(desired))
    allowed = {
        "HttpDev1EnDis", "HddPlaceholder", "PxeDev1EnDis", "HttpDev1Interface",
        "HttpDev1Protocol", "HttpDev1DhcpEnDis", "HttpDev1DnsDhcpEnDis",
        "HttpDev1VlanEnDis", "HttpDev1Uri",
    }
    require(set(desired) <= allowed)
    require(all(key in current and isinstance(value, str) for key, value in desired.items()))
    return {key: value for key, value in desired.items() if current[key] != value}


def reviewed_order(desired, system, options, sources, nic, allow_diskless=False):
    """A reviewed file must describe the complete, strictly reconciled policy."""
    require(isinstance(desired, list) and bool(desired))
    require(all(isinstance(ref, str) and re.fullmatch(r"Boot[0-9A-Fa-f]{4}", ref)
                for ref in desired))
    require(len(desired) == len(set(desired)))
    require(desired == boot_order(system, options, sources, nic, allow_diskless))
    return desired


def settings_override(system, http_boot, armed=False):
    """Normal maintenance preserves disk boot; HTTP requires explicit opt-in."""
    require(isinstance(http_boot, bool) and isinstance(armed, bool))
    require(isinstance(system, Mapping) and isinstance(system.get("Boot"), Mapping))
    boot = system["Boot"]
    require(boot.get("BootSourceOverrideMode") == "UEFI")
    enabled, target = boot.get("BootSourceOverrideEnabled"), boot.get("BootSourceOverrideTarget")
    if not http_boot:
        require(enabled == "Disabled")
    elif armed:
        require(enabled == "Once" and target == "UefiHttp")
    else:
        require(enabled == "Disabled" or (enabled == "Once" and target == "UefiHttp"))
    return True


def bios_stage_attributes(changed, bios, registry):
    """Stage only a real changed owned key with explicit registry writability."""
    require(isinstance(bios, Mapping) and isinstance(registry, Mapping))
    require(text(bios.get("AttributeRegistry"))
            and registry.get("Id") == bios["AttributeRegistry"])
    require(settings_diff(bios.get("Attributes"), changed) == changed)
    registry_entries = registry.get("RegistryEntries")
    require(isinstance(registry_entries, Mapping))
    entries = registry_entries.get("Attributes")
    require(isinstance(entries, list) and all(isinstance(entry, Mapping) for entry in entries))
    for key in changed:
        matches = [entry for entry in entries if entry.get("AttributeName") == key]
        require(len(matches) == 1)
        readonly = [matches[0][name] for name in ("ReadOnly", "Readonly") if name in matches[0]]
        require(readonly and all(flag is False for flag in readonly))
    return dict(changed)


def settings_job(job, job_id, phase, owned_import=None):
    """Validate one exact configuration job; never infer ownership from a state."""
    require(isinstance(job_id, str) and re.fullmatch(r"JID_[0-9]+", job_id))
    require(isinstance(job, Mapping) and job.get("Id") == job_id)
    if owned_import is None:
        require(job.get("JobType") == "BIOSConfiguration")
    else:
        require(isinstance(owned_import, Mapping))
        require(owned_import.get("job_id") == job_id)
        require(job.get("JobType") == "ImportConfiguration")
        previous_ids = owned_import.get("previous_job_ids")
        attributes = owned_import.get("attributes")
        require(isinstance(previous_ids, list) and job_id not in previous_ids)
        require(all(text(value) for value in previous_ids))
        require(isinstance(attributes, Mapping) and bool(attributes))
        require(settings_diff({key: None for key in attributes}, attributes) == attributes)
    require(phase in {"owned", "ready", "complete"})
    state = job.get("JobState")
    require(state in {"New", "Scheduling", "Scheduled", "Starting", "Running", "Completed"}
            or (owned_import is not None and state == "Paused"))
    status = job.get("Status", {})
    require(isinstance(status, Mapping) and status.get("Health", "OK") == "OK")
    require(job.get("TaskStatus", "OK") == "OK")
    if phase == "ready":
        if owned_import is None:
            return state == "Scheduled"
        # Dell NoReboot imports are staged at 20% with SYS296 or the documented
        # pause phrase. Running alone is never readiness.
        return (job.get("PercentComplete") == 20
                and (job.get("MessageId") == "SYS296"
                     or "paused, waiting for reboot" in str(job.get("Message", "")).casefold())
                and state in {"Starting", "Running", "Scheduled", "Paused"})
    if phase == "complete":
        return state == "Completed" and job.get("PercentComplete") == 100
    return True


def _neutral_boot_sequence(live, pending):
    """Compare entry order and contents without firmware's absolute indices."""
    ordered = []
    for entries in (live, pending):
        require(isinstance(entries, list) and bool(entries))
        require(all(isinstance(entry, Mapping) and text(entry.get("Name"))
                    and isinstance(entry.get("Index"), int)
                    and not isinstance(entry["Index"], bool)
                    and entry["Index"] >= 0 for entry in entries))
        require(len({entry["Name"] for entry in entries}) == len(entries))
        require(len({entry["Index"] for entry in entries}) == len(entries))
        ordered.append([
            {key: value for key, value in entry.items() if key != "Index"}
            for entry in sorted(entries, key=lambda entry: entry["Index"])
        ])
    require(ordered[0] == ordered[1])


def settings_guard(state, desired, stage, existing_job_id="", owned_import=None):
    """Reject unrelated pending work, including before a module can delete jobs.

    Exact-ID adoption is narrower than permission to share an active job: the
    sole active BIOS job and all staged values must belong to this desired diff.
    """
    require(stage in {"bios", "order"} and isinstance(state, Mapping))
    system, bios = state.get("system"), state.get("bios")
    pending = state.get("pending_bios")
    sources, pending_sources = state.get("sources"), state.get("pending_sources")
    pending_system, jobs = state.get("pending_system"), state.get("jobs")
    require(all(isinstance(body, Mapping) for body in
                (system, bios, pending, sources, pending_sources, pending_system)))
    require(isinstance(jobs, list))
    require(not bios.get("ResetBiosToDefaultsPending", False))
    current = bios.get("Attributes")
    require(isinstance(current, Mapping))
    terminal = {"Completed", "CompletedWithErrors", "Failed", "Cancelled", "RebootCompleted"}
    active = []
    for job in jobs:
        require(isinstance(job, Mapping) and text(job.get("Id")) and text(job.get("JobState")))
        if job["JobState"] not in terminal:
            active.append(job)
    require(len({job["Id"] for job in jobs}) == len(jobs))
    adopting = bool(existing_job_id)
    require(owned_import is None or (adopting and stage == "bios"))
    if adopting:
        require(len(active) == 1)
        settings_job(active[0], existing_job_id, "owned", owned_import)
        target = active[0].get("TargetSettingsURI")
        if target is not None:
            allowed_targets = (
                {"/redfish/v1/Systems/System.Embedded.1/Bios/Settings"} if stage == "bios" else
                {"/redfish/v1/Systems/System.Embedded.1/Settings",
                 "/redfish/v1/Systems/System.Embedded.1",
                 "/redfish/v1/Systems/System.Embedded.1/Oem/Dell/DellBootSources/Settings"}
            )
            require(path(target) in allowed_targets)
    else:
        require(not active)
    if stage == "bios":
        changed = settings_diff(current, desired)
        if adopting:
            require(bool(changed))
            if owned_import is not None:
                require(owned_import["attributes"] == changed)
            if pending or owned_import is None:
                require(all(key in pending and pending[key] == value for key, value in changed.items()))
        for key, value in pending.items():
            require(adopting and (
                (key in desired and value == desired[key]) or
                (key == "BootMode" and value == current.get(key) == "Uefi")
            ))
    else:
        require(isinstance(desired, list) and bool(desired))
        require(not pending)
    metadata = {"Id", "Name", "Description", "Actions", "Oem", "AttributeRegistry"}
    source_payload = {key: value for key, value in pending_sources.items()
                      if not key.startswith("@") and key not in metadata}
    attributes = source_payload.pop("Attributes", {})
    sequence = source_payload.pop("UefiBootSeq", [])
    require(isinstance(attributes, Mapping))
    require(not source_payload)
    if attributes:
        require(not sequence and set(attributes) == {"UefiBootSeq"})
        sequence = attributes["UefiBootSeq"]
    require(isinstance(sequence, list))
    if sequence:
        require(adopting and (stage == "order" or owned_import is not None))
        source_attributes = sources.get("Attributes", {})
        require(isinstance(source_attributes, Mapping))
        live = sources.get("UefiBootSeq", source_attributes.get("UefiBootSeq"))
        require(isinstance(live, list))
        if stage == "bios":
            _neutral_boot_sequence(live, sequence)
        else:
            live_order = system.get("Boot", {}).get("BootOrder")
            require(isinstance(live_order, list) and len(live) == len(live_order))
            for entries in (live, sequence):
                require(len(entries) == len(desired))
                require(all(isinstance(entry, Mapping) and text(entry.get("Name"))
                            and isinstance(entry.get("Index"), int)
                            and not isinstance(entry["Index"], bool) for entry in entries))
                require({entry["Index"] for entry in entries} == set(range(len(desired))))
                require(len({entry["Name"] for entry in entries}) == len(desired))
            by_name = {entry["Name"]: live_order[entry["Index"]] for entry in live}
            for entry in sequence:
                require(by_name.get(entry["Name"]) == desired[entry["Index"]])
                previous = next(item for item in live if item["Name"] == entry["Name"])
                require({key: value for key, value in entry.items() if key != "Index"}
                        == {key: value for key, value in previous.items() if key != "Index"})
    boot = pending_system.get("Boot", {})
    require(isinstance(boot, Mapping))
    pending_order = None
    for key, value in boot.items():
        if value is None or value == []:
            continue
        if key == "BootSourceOverrideMode":
            require(value == system.get("Boot", {}).get(key) == "UEFI")
        elif key == "BootOrder":
            if adopting and stage == "order":
                require(value == desired)
                pending_order = value
            else:
                # Dell can echo the live order while a bound BIOS import
                # rebuilds network options. The OEM sequence above must be neutral.
                require(owned_import is not None and sequence and isinstance(value, list)
                        and value == system.get("Boot", {}).get(key))
        else:
            require(False)
    require(all(value is None for key, value in pending_system.items()
                if not key.startswith("@") and key not in metadata | {"Boot"}))
    if adopting and stage == "order":
        require(desired != system.get("Boot", {}).get("BootOrder"))
        require(pending_order == desired or bool(sequence))
    return True


def settings_requeue(state, desired, job_id, task):
    """Authorize deletion of only the explicit unchanged Scheduled/0 BIOS job."""
    settings_guard(state, desired, "bios", job_id)
    job = next(job for job in state["jobs"] if job["Id"] == job_id)
    require(job["JobState"] == "Scheduled" and job.get("PercentComplete") == 0)
    require(job.get("MessageId", "JCP001") == "JCP001")
    require(isinstance(task, Mapping) and task.get("Id") == job_id)
    require(task.get("TaskState") == "Starting" and task.get("TaskStatus") == "OK"
            and task.get("PercentComplete") == 0)
    changed = settings_diff(state["bios"]["Attributes"], desired)
    previous = state["pending_bios"]
    require({key: value for key, value in previous.items() if key != "BootMode"} == changed)
    return True


def settings_requeue_pending(state, desired, previous_pending):
    """A deleted own job may leave only its exact previously reviewed delta."""
    require(isinstance(previous_pending, Mapping) and bool(previous_pending))
    changed = settings_diff(state["bios"]["Attributes"], desired)
    require(bool(changed))
    require({key: value for key, value in previous_pending.items() if key != "BootMode"} == changed)
    if "BootMode" in previous_pending:
        require(previous_pending["BootMode"] == state["bios"]["Attributes"].get("BootMode") == "Uefi")
    require(state.get("pending_bios") == {} or state.get("pending_bios") == previous_pending)
    clean = dict(state)
    clean["pending_bios"] = {}
    settings_guard(clean, desired, "bios")
    return True


def new_settings_job(jobs, previous_ids, returned_id=""):
    """Identify only a newly created, sole owned configuration job after staging.

    A missing module job echo is not evidence that no job exists. Empty means
    discovery is still pending, never permission to restage or reset.
    """
    require(isinstance(previous_ids, list))
    require(all(isinstance(value, str) and re.fullmatch(r"JID_[0-9]+", value)
                for value in previous_ids))
    require(len(previous_ids) == len(set(previous_ids)))
    require(isinstance(returned_id, str))
    if returned_id:
        require(re.fullmatch(r"JID_[0-9]+", returned_id) and returned_id not in previous_ids)
    require(isinstance(jobs, list))
    require(all(isinstance(job, Mapping) and text(job.get("Id"))
                and text(job.get("JobState")) for job in jobs))
    require(len({job["Id"] for job in jobs}) == len(jobs))
    terminal = {"Completed", "CompletedWithErrors", "Failed", "Cancelled", "RebootCompleted"}
    active = [job for job in jobs if job["JobState"] not in terminal]
    new = [job for job in jobs if job["Id"] not in previous_ids]
    require(len(active) <= 1 and len(new) <= 1)
    require(all(job["Id"] not in previous_ids for job in active))
    if not new:
        require(not active)
        return ""
    candidate = new[0]
    require(not returned_id or candidate["Id"] == returned_id)
    settings_job(candidate, candidate["Id"], "owned")
    require(candidate in active)
    return candidate["Id"]


def settings_converged(state, desired, stage):
    """Convergence means actual desired values with no pending or active work."""
    try:
        settings_guard(state, desired, stage)
        if stage == "bios":
            return not settings_diff(state["bios"]["Attributes"], desired)
        return state["system"]["Boot"]["BootOrder"] == desired
    except (AnsibleFilterError, KeyError, TypeError, ValueError):
        return False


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
            "idrac_settings_diff": settings_diff,
            "idrac_reviewed_order": reviewed_order,
            "idrac_settings_job": settings_job,
            "idrac_settings_guard": settings_guard,
            "idrac_settings_converged": settings_converged,
            "idrac_new_settings_job": new_settings_job,
            "idrac_settings_requeue": settings_requeue,
            "idrac_settings_requeue_pending": settings_requeue_pending,
            "idrac_bios_stage_attributes": bios_stage_attributes,
            "idrac_settings_override": settings_override,
        }

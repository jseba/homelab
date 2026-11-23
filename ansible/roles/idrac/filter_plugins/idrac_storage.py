"""Create-only H740P policy. Pure consumers; network access stays in tasks."""
import re
from collections.abc import Mapping

from ansible.errors import AnsibleFilterError


CONTROLLER = "RAID.Integrated.1-1"
STORAGE = "/redfish/v1/Systems/System.Embedded.1/Storage/"
DRIVES = tuple(f"Disk.Bay.{bay}:Enclosure.Internal.0-1:{CONTROLLER}" for bay in (0, 1))
VOLUME_NAME = "r640-raid0"
TERMINAL = {"Completed", "CompletedWithErrors", "Failed", "Cancelled", "RebootCompleted"}
METADATA = {"Id", "Name", "Description", "Actions", "AttributeRegistry"}


def require(condition, message="Incomplete or conflicting storage discovery"):
    if not condition:
        raise AnsibleFilterError(message)


def uri(body):
    require(isinstance(body, Mapping) and isinstance(body.get("@odata.id"), str))
    return body["@odata.id"]


def links(collection):
    require(isinstance(collection, Mapping) and isinstance(collection.get("Members"), list))
    require(not collection.get("Members@odata.nextLink") and not collection.get("@odata.nextLink"))
    values = [uri(member) for member in collection["Members"]]
    require(len(values) == len(set(values)))
    require(isinstance(collection.get("Members@odata.count"), int) and not isinstance(collection["Members@odata.count"], bool)
            and collection["Members@odata.count"] == len(values))
    return values


def drive_links(body):
    require(isinstance(body, Mapping) and isinstance(body.get("Drives"), list))
    values = [uri(link) for link in body["Drives"]]
    count = body.get("Drives@odata.count", len(values))
    require(isinstance(count, int) and not isinstance(count, bool)
            and count == len(values) and len(values) == len(set(values)))
    require(not body.get("Drives@odata.nextLink"))
    return values


def documents(state):
    require(isinstance(state, Mapping))
    result = [state[key] for key in ("system", "manager", "bios", "sources", "storage_collection")]
    for key in ("attributes", "controllers", "drives", "volume_collections", "volumes"):
        require(isinstance(state.get(key), list))
        result.extend(state[key])
    require(all(isinstance(body, Mapping) for body in result))
    require(set(links(state["storage_collection"])) == {uri(body) for body in state["controllers"]}
            and len(state["controllers"]) == len(links(state["storage_collection"])))
    expected_drives = {link for body in state["controllers"] if "Drives" in body
                       for link in drive_links(body)}
    require(expected_drives == {uri(body) for body in state["drives"]}
            and len(state["drives"]) == len(expected_drives))
    expected_collections = {uri(body["Volumes"]) for body in state["controllers"] if "Volumes" in body}
    require(expected_collections == {uri(body) for body in state["volume_collections"]}
            and len(state["volume_collections"]) == len(expected_collections))
    expected_volumes = {link for body in state["volume_collections"] for link in links(body)}
    require(expected_volumes == {uri(body) for body in state["volumes"]}
            and len(state["volumes"]) == len(expected_volumes))
    return result


def settings(state):
    """Enumerate every advertised settings object, including embedded controllers."""
    found = {}

    def visit(body):
        if isinstance(body, Mapping):
            if "@Redfish.Settings" in body:
                annotation = body["@Redfish.Settings"]
                require(isinstance(annotation, Mapping))
                link = annotation.get("SettingsObject")
                key = uri(link)
                require(key not in found or found[key]["current"] == body)
                found[key] = {"link": link, "current": body}
            for key, value in body.items():
                if key != "@Redfish.Settings":
                    visit(value)
        elif isinstance(body, list):
            for value in body:
                visit(value)

    for body in documents(state):
        visit(body)
    # These three pending namespaces must be observed, not silently omitted.
    for key in ("system", "bios", "sources"):
        require("@Redfish.Settings" in state[key])
    return list(found.values())


def job_links(state):
    """Return advertised job collections; never guess an unadvertised authority."""
    found = {}
    bodies = documents(state) + list(state.get("pending", {}).values())
    for body in bodies:
        for source in (body, body.get("Links", {})):
            for link in (source.get("Jobs"), source.get("Oem", {}).get("Dell", {}).get("Jobs")):
                if link is not None:
                    found[uri(link)] = link
    expected = "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs"
    require(expected in found, "Missing complete Dell job discovery")
    return list(found.values())


def pending_fillers(current):
    """Only documented settings-delta fillers, not generic falsy exemptions."""
    location = current.get("@odata.id", "")
    if location == "/redfish/v1/Systems/System.Embedded.1":
        fields = {"BootSourceOverrideMode", "BootSourceOverrideTarget",
                  "BootSourceOverrideEnabled", "UefiTargetBootSourceOverride", "StopBootOnFault"}
        return {("AssetTag",): None, ("Boot", "BootOrder"): [],
                **{("Boot", key): None for key in fields}}
    if location.endswith("/Bios") or "/Oem/Dell/DellAttributes/" in location:
        return {("Attributes",): {}}
    if location.endswith("/Oem/Dell/DellBootSources"):
        return {("Attributes",): {}, ("UefiBootSeq",): [], ("Attributes", "UefiBootSeq"): []}
    return {}


def same_json_kind(left, right):
    if left is None or right is None:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool)
    return any(isinstance(left, kind) and isinstance(right, kind)
               for kind in (Mapping, list, str, int, float))


def same_pending(value, current, path, fillers):
    if path in fillers and same_json_kind(value, fillers[path]) and value == fillers[path]:
        return True
    if isinstance(value, Mapping):
        if not isinstance(current, Mapping):
            if current is not None or path not in fillers or not isinstance(fillers[path], Mapping):
                return False
            current = {}
        return all((key.startswith("@odata.") and key != "@odata.id")
                   or key == "@Redfish.Settings"
                   or ((key in current or path + (key,) in fillers)
                       and same_pending(item, current.get(key), path + (key,), fillers))
                   for key, item in value.items())
    if isinstance(value, list):
        return (isinstance(current, list) and len(value) == len(current)
                and all(same_pending(item, actual, path + ("*",), fillers)
                        for item, actual in zip(value, current)))
    return same_json_kind(value, current) and value == current


def pending_clean(state):
    pending = state.get("pending")
    require(isinstance(pending, Mapping))
    expected = settings(state)
    require(set(pending) == {uri(entry["link"]) for entry in expected})
    for entry in expected:
        body = pending[uri(entry["link"])]
        require(isinstance(body, Mapping))
        fillers = pending_fillers(entry["current"])
        for key, value in body.items():
            mutable_name = key == "Name" and "/Volumes/" in entry["current"].get("@odata.id", "")
            if key.startswith("@odata.") or key == "@Redfish.Settings" or (key in METADATA and not mutable_name):
                continue
            if key == "Oem":
                require(isinstance(value, Mapping))
                # Dell places a read-only job-collection link in settings documents.
                value = {vendor: ({name: item for name, item in values.items() if name != "Jobs"}
                                  if vendor == "Dell" and isinstance(values, Mapping) else values)
                         for vendor, values in value.items()}
                if value == {} or value == {"Dell": {}}:
                    continue
            require((key in entry["current"] or (key,) in fillers)
                    and same_pending(value, entry["current"].get(key), (key,), fillers),
                    "Pending settings require separate operator preparation")
    require(state["bios"].get("ResetBiosToDefaultsPending", False) is False)
    collections = state.get("job_collections")
    jobs = state.get("jobs")
    require(isinstance(collections, list) and isinstance(jobs, list))
    require({uri(body) for body in collections} == {uri(link) for link in job_links(state)})
    advertised = {link for collection in collections for link in links(collection)}
    require(advertised == {uri(job) for job in jobs} and len(jobs) == len(advertised))
    ids = set()
    for job in jobs:
        require(isinstance(job.get("Id"), str) and re.fullmatch(r"JID_[0-9]+", job["Id"]))
        require(job["Id"] not in ids and job.get("JobState") in TERMINAL,
                "Active or unknown jobs require separate operator preparation")
        ids.add(job["Id"])
    return sorted(ids)


def no_foreign(body):
    """Ready/Online are explicit RAID states; reject additional foreign flags too."""
    if isinstance(body, Mapping):
        for key, value in body.items():
            if key.startswith("Foreign"):
                require(value is False or value is None or value in (0, "", "None", "Absent", "NotForeign"),
                        "Foreign configuration requires separate operator preparation")
            if key not in {"Actions", "@Redfish.Settings"} and not key.startswith("@"):
                no_foreign(value)
    elif isinstance(body, list):
        for value in body:
            no_foreign(value)


def healthy(body):
    require(body.get("Status", {}).get("Health") == "OK"
            and body.get("Status", {}).get("State") == "Enabled",
            "Storage must be healthy and enabled")
    require(not body.get("Operations", []), "Storage operation already in progress")
    no_foreign(body)


def _plan(state, action, check_mode):
    """Return a fixed create request or exact convergence; never repair topology."""
    require(action in {"inspect", "apply"} and type(check_mode) is bool,
            "Storage action must be inspect or apply with a boolean check mode")
    previous_ids = pending_clean(state)
    require(state["system"].get("Id") == "System.Embedded.1"
            and state["system"].get("Model") == "PowerEdge R640")
    selected = [body for body in state["controllers"] if body.get("Id") == CONTROLLER]
    require(len(selected) == 1, "Expected exactly one H740P controller")
    controller = selected[0]
    require(uri(controller) == STORAGE + CONTROLLER)
    require(controller.get("Name", "").strip().casefold() == "perc h740p mini")
    require(controller.get("Oem", {}).get("Dell", {}).get("DellController", {}).get("CurrentControllerMode") == "RAID")
    healthy(controller)
    embedded = controller.get("StorageControllers")
    require(isinstance(embedded, list) and len(embedded) == 1)
    require("RAID0" in embedded[0].get("SupportedRAIDTypes", []), "Controller must advertise RAID0")
    drive_refs = drive_links(controller)
    expected_uris = {STORAGE + "Drives/" + drive for drive in DRIVES}
    require(len(drive_refs) == 2 and set(drive_refs) == expected_uris,
            "Expected exactly the two stable H740P bay 0/1 drive IDs")
    drives = [body for body in state["drives"] if uri(body) in expected_uris]
    require(len(drives) == 2 and {body.get("Id") for body in drives} == set(DRIVES))
    names = [body.get("Name") for body in drives]
    require(all(isinstance(name, str) and name.strip() for name in names)
            and len({name.strip().casefold() for name in names}) == 2,
            "Drives must have two unique nonempty discovered names")
    for drive in drives:
        require(uri(drive) == STORAGE + "Drives/" + drive["Id"])
        healthy(drive)
        require(drive.get("Protocol") == "SATA" and drive.get("MediaType") == "SSD",
                "Expected 800GB-class SATA SSDs")
        size = drive.get("CapacityBytes")
        require(isinstance(size, int) and not isinstance(size, bool)
                and 790_000_000_000 <= size <= 810_000_000_000,
                "Expected 800GB-class SATA SSD capacity")
    collection_uri = uri(controller.get("Volumes"))
    require(collection_uri == STORAGE + CONTROLLER + "/Volumes")
    collections = [body for body in state["volume_collections"] if uri(body) == collection_uri]
    require(len(collections) == 1)
    collection = collections[0]
    require("Immediate" in collection.get("@Redfish.OperationApplyTimeSupport", {}).get("SupportedValues", []),
            "Controller must explicitly advertise Immediate volume creation")
    volume_links = links(collection)
    volumes = [body for body in state["volumes"] if uri(body) in volume_links]
    require(len(volumes) == len(volume_links) and {uri(body) for body in volumes} == set(volume_links))
    require(len(volumes) <= 1, "Conflicting existing volume topology; no automatic deletion")
    for drive in drives:
        raid_status = drive.get("Oem", {}).get("Dell", {}).get("DellPhysicalDisk", {}).get("RaidStatus")
        require(raid_status == ("Online" if volumes else "Ready"),
                "Expected nonforeign Ready disks for creation, Online members for convergence")
    if volumes:
        volume = volumes[0]
        healthy(volume)
        require(isinstance(volume.get("Id"), str)
                and re.fullmatch(r"Disk[.]Virtual[.][0-9]+:" + re.escape(CONTROLLER), volume["Id"]))
        require(uri(volume) == collection_uri + "/" + volume["Id"])
        require(volume.get("Name") == VOLUME_NAME, "Existing volume name is not sufficient for adoption")
        raid = volume["RAIDType"] if "RAIDType" in volume else (
            "RAID0" if volume.get("VolumeType") == "NonRedundant" else None)
        require(raid == "RAID0", "Existing RAID topology differs")
        # Dell generations expose members at either location; conflicting dual records fail.
        members = [drive_links(volume)] if "Drives" in volume else []
        if "Drives" in volume.get("Links", {}):
            members.append(drive_links(volume["Links"]))
        members = [values for values in members if values]
        require(bool(members))
        require(all(len(values) == 2 and set(values) == expected_uris for values in members),
                "Existing volume members differ")
        capacity = volume.get("CapacityBytes")
        require(isinstance(capacity, int) and not isinstance(capacity, bool)
                and 1_500_000_000_000 <= capacity <= 1_599_070_011_392,
                "Existing volume capacity differs")
        require(volume.get("Encrypted") is False, "Existing encryption policy differs")
        require(volume.get("ReadCachePolicy") == "Off"
                and volume.get("WriteCachePolicy") == "WriteThrough"
                and volume.get("Oem", {}).get("Dell", {}).get("DellVolume", {}).get("DiskCachePolicy") == "Disabled",
                "Existing cache policies differ")
    args = {} if volumes else {
        "state": "present", "controller_id": CONTROLLER, "name": VOLUME_NAME,
        "raid_type": "RAID0", "encrypted": False, "apply_time": "Immediate",
        "reboot_server": False, "force_reboot": False, "job_wait": False,
        # The collection's documented oem mapping merges at the payload root.
        # R640 requires top-level Drives; do not give module.drives a second topology.
        "oem": {"Drives": [{"@odata.id": STORAGE + "Drives/" + drive} for drive in DRIVES],
                "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
                "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}}},
    }
    return {"converged": bool(volumes), "would_create": not volumes,
            "create": not volumes and action == "apply" and not check_mode,
            "module_args": args, "previous_job_ids": previous_ids,
            "drive_names": names, "controller": CONTROLLER,
            "volume": VOLUME_NAME, "apply_time": "Immediate"}


def plan(state, action="inspect", check_mode=False):
    try:
        return _plan(state, action, check_mode)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise AnsibleFilterError("Malformed or incomplete storage discovery") from None


def job_result(result, previous_ids):
    """Bind a returned task to a new ID before independently GETting that job."""
    require(isinstance(result, Mapping) and isinstance(previous_ids, list))
    task = result.get("task")
    require(isinstance(task, Mapping))
    job_id = task.get("id")
    require(isinstance(job_id, str) and re.fullmatch(r"JID_[0-9]+", job_id)
            and job_id not in previous_ids, "Missing or reused storage job identity; inspect before retrying")
    require(task.get("uri") == "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/" + job_id)
    return {"id": job_id, "uri": task["uri"]}


def job_complete(body, job_id):
    require(isinstance(body, Mapping) and body.get("Id") == job_id)
    require(body.get("JobType") == "RealTimeNoRebootConfiguration",
            "Storage job is not a realtime no-reboot job")
    require(body.get("JobState") in {"New", "Starting", "Scheduled", "Running", "Completed"},
            "Storage job failed or entered an unknown state; no automatic retry")
    require(body.get("Status", {}).get("Health", "OK") == "OK"
            and body.get("TaskStatus", "OK") == "OK")
    progress = body.get("PercentComplete")
    require(isinstance(progress, int) and not isinstance(progress, bool) and 0 <= progress <= 100)
    return body["JobState"] == "Completed" and progress == 100


class FilterModule:
    def filters(self):
        return {"idrac_storage_settings": settings, "idrac_storage_job_links": job_links,
                "idrac_storage_plan": plan, "idrac_storage_job_result": job_result,
                "idrac_storage_job_complete": job_complete}

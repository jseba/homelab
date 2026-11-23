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


class StoragePlanError(AnsibleFilterError):
    """An error whose message is authored by this module, not discovery data."""


def require(condition, message="Malformed or incomplete storage discovery"):
    if not condition:
        raise StoragePlanError(message)


def uri(body):
    require(isinstance(body, Mapping) and isinstance(body.get("@odata.id"), str),
            "A discovered resource is missing its link")
    return body["@odata.id"]


def links(collection):
    require(isinstance(collection, Mapping) and isinstance(collection.get("Members"), list),
            "A discovered collection is missing its members list")
    require(not collection.get("Members@odata.nextLink") and not collection.get("@odata.nextLink"),
            "A discovered collection is paginated and incomplete")
    values = [uri(member) for member in collection["Members"]]
    require(len(values) == len(set(values)), "A discovered collection contains duplicate member links")
    require(isinstance(collection.get("Members@odata.count"), int) and not isinstance(collection["Members@odata.count"], bool)
            and collection["Members@odata.count"] == len(values),
            "A discovered collection member count does not match its links")
    return values


def drive_links(body):
    require(isinstance(body, Mapping) and isinstance(body.get("Drives"), list),
            "A storage resource is missing its drive links")
    values = [uri(link) for link in body["Drives"]]
    count = body.get("Drives@odata.count", len(values))
    require(isinstance(count, int) and not isinstance(count, bool)
            and count == len(values) and len(values) == len(set(values)),
            "Drive link count is invalid or drive links are duplicated")
    require(not body.get("Drives@odata.nextLink"), "Drive links are paginated and incomplete")
    return values


def documents(state):
    require(isinstance(state, Mapping), "Storage discovery state must be an object")
    result = [state[key] for key in ("system", "manager", "bios", "sources", "storage_collection")]
    for key in ("attributes", "controllers", "drives", "volume_collections", "volumes"):
        require(isinstance(state.get(key), list), "Storage discovery resource lists are missing or malformed")
        result.extend(state[key])
    require(all(isinstance(body, Mapping) for body in result), "Storage discovery resources must be objects")
    require(set(links(state["storage_collection"])) == {uri(body) for body in state["controllers"]}
            and len(state["controllers"]) == len(links(state["storage_collection"])),
            "Storage collection controller links do not match discovered controllers")
    expected_drives = {link for body in state["controllers"] if "Drives" in body
                       for link in drive_links(body)}
    require(expected_drives == {uri(body) for body in state["drives"]}
            and len(state["drives"]) == len(expected_drives),
            "Controller drive links do not match discovered drive resources")
    expected_collections = {uri(body["Volumes"]) for body in state["controllers"] if "Volumes" in body}
    require(expected_collections == {uri(body) for body in state["volume_collections"]}
            and len(state["volume_collections"]) == len(expected_collections),
            "Controller volume collection links do not match discovered collections")
    expected_volumes = {link for body in state["volume_collections"] for link in links(body)}
    require(expected_volumes == {uri(body) for body in state["volumes"]}
            and len(state["volumes"]) == len(expected_volumes),
            "Volume collection links do not match discovered volumes")
    return result


def settings(state):
    """Enumerate every advertised settings object, including embedded controllers."""
    found = {}

    def visit(body):
        if isinstance(body, Mapping):
            if "@Redfish.Settings" in body:
                annotation = body["@Redfish.Settings"]
                require(isinstance(annotation, Mapping), "A settings annotation is malformed")
                link = annotation.get("SettingsObject")
                key = uri(link)
                require(key not in found or found[key]["current"] == body,
                        "A settings link is advertised by conflicting resources")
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
        require("@Redfish.Settings" in state[key], "System, BIOS and boot sources must advertise settings links")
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


def pending_diagnostics(state):
    """Project all observed namespaces without relaxing discovery completeness."""
    pending = state.get("pending")
    require(isinstance(pending, Mapping), "Pending settings discovery must be an object")
    expected = settings(state)
    require(set(pending) == {uri(entry["link"]) for entry in expected},
            "Pending settings resources do not match advertised settings links")
    return _pending_projection(expected, pending)


def pending_resource_diagnostics(current, body):
    """Project one real current/settings pair using its advertised settings URI."""
    require(isinstance(current, Mapping))
    annotation = current.get("@Redfish.Settings")
    require(isinstance(annotation, Mapping))
    link = annotation.get("SettingsObject")
    return _pending_projection([{"link": link, "current": current}], {uri(link): body})


def _pending_projection(expected, pending):
    """Return property locations and JSON shapes only, never field values."""
    report = []

    def shape(value, present=True):
        if not present:
            return {"type": "missing"}
        if value is None:
            return {"type": "null"}
        for kind, name in ((bool, "boolean"), (Mapping, "object"), (list, "array"),
                           (str, "string"), (int, "number"), (float, "number")):
            if isinstance(value, kind):
                result = {"type": name}
                if isinstance(value, (Mapping, list, str)):
                    result["empty"] = len(value) == 0
                return result
        return {"type": "unknown"}

    def compare(location, value, current, path, pointer, fillers, present=True):
        if present and same_pending(value, current, path, fillers):
            return
        if isinstance(value, Mapping) and (isinstance(current, Mapping) or
                (current is None and path in fillers and isinstance(fillers[path], Mapping))) and present:
            actual = current if isinstance(current, Mapping) else {}
            for key, item in value.items():
                if (key.startswith("@odata.") and key != "@odata.id") or key == "@Redfish.Settings":
                    continue
                compare(location, item, actual.get(key), path + (key,),
                        pointer + "/" + key.replace("~", "~0").replace("/", "~1"),
                        fillers, key in actual or path + (key,) in fillers)
            return
        if isinstance(value, list) and isinstance(current, list) and present:
            for index in range(max(len(value), len(current))):
                if index < len(value) and index < len(current):
                    compare(location, value[index], current[index], path + ("*",),
                            pointer + "/" + str(index), fillers)
                else:
                    report.append({"uri": location, "path": pointer + "/" + str(index),
                                   "reason": "array_length_mismatch",
                                   "pending": shape(value[index] if index < len(value) else None, index < len(value)),
                                   "current": shape(current[index] if index < len(current) else None, index < len(current))})
            return
        report.append({"uri": location, "path": pointer,
                       "reason": "unknown_property" if not present else
                                 "type_mismatch" if not same_json_kind(value, current) else "value_mismatch",
                       "pending": shape(value), "current": shape(current, present)})

    for entry in expected:
        location = uri(entry["link"])
        # Never expose an unchecked advertised string as a diagnostic URI.
        require(re.fullmatch(r"/redfish/v1/[A-Za-z0-9_.:/-]+", location) is not None
                and all(part not in {".", ".."} for part in location.split("/")),
                "A pending settings link is not a valid local Redfish path")
        body = pending[location]
        require(isinstance(body, Mapping), "A pending settings resource must be an object")
        current = entry["current"]
        fillers = pending_fillers(current)
        for key, value in body.items():
            mutable_name = key == "Name" and "/Volumes/" in current.get("@odata.id", "")
            if key.startswith("@odata.") or key == "@Redfish.Settings" or (key in METADATA and not mutable_name):
                continue
            if key == "@Redfish.SettingsApplyTime" and isinstance(value, Mapping):
                if (set(value) == {"@odata.type", "ApplyTime"}
                        and isinstance(value.get("@odata.type"), str)
                        and re.fullmatch(r"#Settings[.]v1_[0-9]+_[0-9]+[.]PreferredApplyTime",
                                         value["@odata.type"])
                        and isinstance(value.get("ApplyTime"), str)
                        and value.get("ApplyTime") in {
                            "Immediate", "OnReset", "AtMaintenanceWindowStart", "InMaintenanceWindowOnReset"}):
                    continue
            if key == "Oem":
                require(isinstance(value, Mapping))
                value = {vendor: ({name: item for name, item in values.items()
                                   if not (name in {"@odata.context", "@odata.type"} and isinstance(item, str))
                                   and not (name == "Jobs" and isinstance(item, Mapping)
                                            and set(item) == {"@odata.id"}
                                            and isinstance(item["@odata.id"], str)
                                            and re.fullmatch(r"/redfish/v1/Managers/[A-Za-z0-9_.-]+/Oem/Dell/Jobs",
                                                             item["@odata.id"]))}
                                  if vendor == "Dell" and isinstance(values, Mapping) else values)
                         for vendor, values in value.items()}
                if value == {} or value == {"Dell": {}}:
                    continue
            compare(location, value, current.get(key), (key,),
                    "/" + key.replace("~", "~0").replace("/", "~1"), fillers,
                    key in current or (key,) in fillers)
    return report


def pending_clean(state):
    require(not pending_diagnostics(state),
            "Pending settings require separate operator preparation")
    require(state["bios"].get("ResetBiosToDefaultsPending", False) is False,
            "BIOS reset to defaults is pending")
    collections = state.get("job_collections")
    jobs = state.get("jobs")
    require(isinstance(collections, list) and isinstance(jobs, list),
            "Job collections and jobs must be discovered as lists")
    require({uri(body) for body in collections} == {uri(link) for link in job_links(state)},
            "Discovered job collections do not match advertised job links")
    advertised = {link for collection in collections for link in links(collection)}
    require(advertised == {uri(job) for job in jobs} and len(jobs) == len(advertised),
            "Job collection links do not match discovered jobs")
    ids = set()
    for job in jobs:
        job_id = job.get("Id")
        require(isinstance(job_id, str) and re.fullmatch(r"(?:JID|RID)_[0-9]+", job_id),
                "A discovered job has a missing or malformed ID")
        require(job_id not in ids, "Discovered job IDs must be unique")
        require(job.get("JobState") in TERMINAL,
                "Active or unknown jobs require separate operator preparation")
        if job_id.startswith("RID_"):
            # Dell retains completed host reboots in the same queue as configuration jobs.
            require(uri(job) == "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/" + job_id
                    and job.get("JobType") == "RebootNoForce"
                    and job["JobState"] == "RebootCompleted"
                    and isinstance(job.get("PercentComplete"), int) and job["PercentComplete"] == 100,
                    "A reboot record is not a verified completed Dell reboot")
        ids.add(job_id)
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
            and state["system"].get("Model") == "PowerEdge R640",
            "Expected System.Embedded.1 on a PowerEdge R640")
    selected = [body for body in state["controllers"] if body.get("Id") == CONTROLLER]
    require(len(selected) == 1, "Expected exactly one H740P controller")
    controller = selected[0]
    require(uri(controller) == STORAGE + CONTROLLER, "H740P controller link does not match its expected ID")
    require(controller.get("Name", "").strip().casefold() == "perc h740p mini",
            "Expected PERC H740P Mini controller name")
    require(controller.get("Oem", {}).get("Dell", {}).get("DellController", {}).get("CurrentControllerMode") == "RAID",
            "H740P controller must be in RAID mode")
    healthy(controller)
    embedded = controller.get("StorageControllers")
    require(isinstance(embedded, list) and len(embedded) == 1,
            "Expected exactly one embedded H740P controller record")
    require("RAID0" in embedded[0].get("SupportedRAIDTypes", []), "Controller must advertise RAID0")
    drive_refs = drive_links(controller)
    expected_uris = set(drive_refs)
    require(len(drive_refs) == 2 and len(expected_uris) == 2,
            "Expected exactly the two stable H740P bay 0/1 drive IDs")
    drives = [body for body in state["drives"] if uri(body) in expected_uris]
    require(len(drives) == 2 and {body.get("Id") for body in drives} == set(DRIVES)
            and {uri(body) for body in drives} == expected_uris,
            "H740P drive members must be the expected bay 0 and bay 1 IDs")
    names = [body.get("Name") for body in drives]
    require(all(isinstance(name, str) and name.strip() for name in names)
            and len({name.strip().casefold() for name in names}) == 2,
            "Drives must have two unique nonempty discovered names")
    for drive in drives:
        require(uri(drive) in {
            STORAGE + "Drives/" + drive["Id"],
            uri(controller) + "/Drives/" + drive["Id"]},
            "H740P drive link does not match its expected drive ID")
        healthy(drive)
        require(drive.get("Protocol") == "SATA" and drive.get("MediaType") == "SSD",
                "Expected 800GB-class SATA SSDs")
        size = drive.get("CapacityBytes")
        require(isinstance(size, int) and not isinstance(size, bool)
                and 790_000_000_000 <= size <= 810_000_000_000,
                "Expected 800GB-class SATA SSD capacity")
    collection_uri = uri(controller.get("Volumes"))
    require(collection_uri == STORAGE + CONTROLLER + "/Volumes",
            "H740P volume collection link does not match the controller")
    collections = [body for body in state["volume_collections"] if uri(body) == collection_uri]
    require(len(collections) == 1, "Expected exactly one H740P volume collection")
    collection = collections[0]
    require("Immediate" in collection.get("@Redfish.OperationApplyTimeSupport", {}).get("SupportedValues", []),
            "Controller must explicitly advertise Immediate volume creation")
    volume_links = links(collection)
    volumes = [body for body in state["volumes"] if uri(body) in volume_links]
    require(len(volumes) == len(volume_links) and {uri(body) for body in volumes} == set(volume_links),
            "H740P volume links do not match discovered volume resources")
    require(len(volumes) <= 1, "Conflicting existing volume topology; no automatic deletion")
    for drive in drives:
        raid_status = drive.get("Oem", {}).get("Dell", {}).get("DellPhysicalDisk", {}).get("RaidStatus")
        require(raid_status == ("Online" if volumes else "Ready"),
                "Expected nonforeign Ready disks for creation, Online members for convergence")
    if volumes:
        volume = volumes[0]
        healthy(volume)
        require(isinstance(volume.get("Id"), str)
                and re.fullmatch(r"Disk[.]Virtual[.][0-9]+:" + re.escape(CONTROLLER), volume["Id"]),
                "Existing volume ID does not identify an H740P virtual disk")
        require(uri(volume) == collection_uri + "/" + volume["Id"],
                "Existing volume link does not match its ID and collection")
        require(volume.get("Name") == VOLUME_NAME, "Existing volume name is not sufficient for adoption")
        raid = volume["RAIDType"] if "RAIDType" in volume else (
            "RAID0" if volume.get("VolumeType") == "NonRedundant" else None)
        require(raid == "RAID0", "Existing RAID topology differs")
        # Dell generations expose members at either location; conflicting dual records fail.
        members = [drive_links(volume)] if "Drives" in volume else []
        if "Drives" in volume.get("Links", {}):
            members.append(drive_links(volume["Links"]))
        members = [values for values in members if values]
        require(bool(members), "Existing volume must advertise drive members")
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
    create_body = {} if volumes else {
        "Name": VOLUME_NAME, "RAIDType": "RAID0", "Encrypted": False,
        "@Redfish.OperationApplyTime": "Immediate",
        "Drives": [{"@odata.id": uri(drive)} for drive in
                   sorted(drives, key=lambda body: DRIVES.index(body["Id"]))],
        "ReadCachePolicy": "Off", "WriteCachePolicy": "WriteThrough",
        "Oem": {"Dell": {"DellVolume": {"DiskCachePolicy": "Disabled"}}},
    }
    return {"converged": bool(volumes), "would_create": not volumes,
            "create": not volumes and action == "apply" and not check_mode,
            "create_body": create_body, "volume_collection": collection_uri,
            "previous_job_ids": previous_ids,
            "drive_names": names, "controller": CONTROLLER,
            "volume": VOLUME_NAME, "apply_time": "Immediate"}


def plan(state, action="inspect", check_mode=False):
    try:
        return _plan(state, action, check_mode)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise StoragePlanError("Malformed or incomplete storage discovery") from None


def plan_diagnostics(state, action="inspect", check_mode=False):
    """Expose only module-authored static errors, never untrusted exception text."""
    try:
        return {"plan": plan(state, action, check_mode), "error": ""}
    except StoragePlanError as error:
        return {"error": str(error)}
    except AnsibleFilterError:
        return {"error": "Malformed or incomplete storage discovery"}


def failure(result):
    """Project only bounded, recognized failure metadata from protected results."""
    if not isinstance(result, Mapping):
        return []
    if "results" in result:
        if not isinstance(result["results"], list):
            return []
        items = [item for item in result["results"]
                 if isinstance(item, Mapping) and item.get("failed") is True]
    else:
        items = [result]
    output = []
    for item in items:
        status = item.get("status")
        if not isinstance(status, int) or isinstance(status, bool) or not (status == -1 or 100 <= status <= 599):
            continue
        entry = {"status": status}
        if status == -1:
            entry["classification"] = "transport_error"
        body = item.get("json")
        if isinstance(body, Mapping):
            candidates = [body.get("MessageId")]
            error = body.get("error")
            if isinstance(error, Mapping):
                extended = error.get("@Message.ExtendedInfo")
                if isinstance(extended, list):
                    candidates.extend(info.get("MessageId") for info in extended if isinstance(info, Mapping))
            ids = []
            for value in candidates:
                if (isinstance(value, str) and len(value) <= 128
                        and re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9]*[.][0-9]+[.][0-9]+[.][A-Za-z][A-Za-z0-9]*|[A-Z]{2,12}[0-9]{1,6})", value)
                        and value not in ids):
                    ids.append(value)
            if ids:
                entry["message_ids"] = ids
            state = body.get("JobState")
            if isinstance(state, str) and state in {
                    "New", "Starting", "Scheduled", "Running", "Completed", "CompletedWithErrors",
                    "Failed", "Cancelled", "RebootCompleted", "Pending", "Suspended", "Interrupted",
                    "Exception", "Killed"}:
                entry["job_state"] = state
            job_id = body.get("Id")
            if isinstance(job_id, str) and re.fullmatch(r"JID_[0-9]+", job_id):
                entry["job_id"] = job_id
            progress = body.get("PercentComplete")
            if isinstance(progress, int) and not isinstance(progress, bool) and 0 <= progress <= 100:
                entry["percent_complete"] = progress
        output.append(entry)
    return output


def job_result(location, previous_ids, origin):
    """Extract a new job identity, never an untrusted URL to follow."""
    require(isinstance(location, str) and isinstance(previous_ids, list)
            and isinstance(origin, str) and re.fullmatch(r"https://[^/?#\s@]+", origin),
            "Missing or malformed storage job Location; inspect before retrying")
    path = location[len(origin):] if location.startswith(origin + "/") else location
    match = re.fullmatch(
        r"/redfish/v1/(?:Managers/iDRAC[.]Embedded[.]1/(?:Oem/Dell/)?Jobs"
        r"|TaskService/(?:Tasks|TaskMonitors)|JobService/Jobs)/(JID_[0-9]+)", path)
    require(match is not None, "Unexpected storage job Location; inspect before retrying")
    job_id = match.group(1)
    require(job_id not in previous_ids,
            "Reused storage job identity; inspect before retrying")
    return {"id": job_id,
            "uri": "/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/" + job_id}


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
                "idrac_storage_pending_diagnostics": pending_diagnostics,
                "idrac_storage_plan": plan, "idrac_storage_plan_diagnostics": plan_diagnostics,
                "idrac_storage_failure": failure, "idrac_storage_job_result": job_result,
                "idrac_storage_job_complete": job_complete}

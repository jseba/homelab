#!/usr/bin/env python3
"""Preview and verify the reviewed, explicitly assigned Omni machine classes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from difflib import unified_diff
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent.parent.parent
OMNI = ROOT / "omni"
INVENTORY = ROOT / "ansible" / "idrac-inventory.yml"
CLASS_NAMES = {"control-plane": "bare-metal-control-plane", "worker": "bare-metal-worker"}
PREFIX = "kosmos/"
MANUFACTURER = PREFIX + "manufacturer"
MODEL = PREFIX + "model"
PLACEMENT = PREFIX + "placement"
PUBLIC_LABELS = {MANUFACTURER, MODEL, PLACEMENT}
RETIRED_SERVICE_TAG = PREFIX + "service-tag"
PLATFORM_LABELS_INITIALIZED = "omni.sidero.dev/platform-tag-labels-initialized"


class Stop(Exception):
    pass


def fail(message):
    raise Stop(message)


def run(args, *, private=False, **kwargs):
    try:
        result = subprocess.run(args, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **kwargs)
    except OSError as exc:
        fail(f"cannot run {args[0]}: {exc}")
    if result.returncode:
        diagnostic = "" if private or not result.stderr.strip() else f": {result.stderr.strip()}"
        fail(f"{args[0]} failed ({result.returncode}){diagnostic}")
    return result.stdout


def documents(text, source):
    decoder = json.JSONDecoder()
    items = []
    pos = 0
    try:
        while pos < len(text):
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos == len(text):
                break
            item, pos = decoder.raw_decode(text, pos)
            if isinstance(item, list):
                items.extend(item)
            else:
                items.append(item)
    except ValueError as exc:
        fail(f"invalid JSON from {source}: {exc}")
    if any(not isinstance(item, dict) for item in items):
        fail(f"expected resource objects from {source}")
    return items


def yaml_documents(path):
    return documents(run(["yq", "-o=json", "-I=0", ".", str(path)]), str(path))


def read_json(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream, object_pairs_hook=unique_pairs)
    except (OSError, ValueError) as exc:
        fail(f"cannot read {path}: {exc}")


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def normalized(value, where):
    try:
        if not isinstance(value, str):
            raise ValueError("not a string")
        parsed = str(uuid.UUID(value))
        if value.lower() != parsed:
            raise ValueError("expected canonical UUID")
        return parsed
    except (ValueError, AttributeError):
        fail(f"{where}: invalid UUID {value!r}")


def indexed(resources, kind, uuid_ids=False):
    result = {}
    for resource in resources:
        metadata = resource.get("metadata")
        if not isinstance(metadata, dict) or not isinstance(metadata.get("id"), str):
            fail(f"{kind}: resource missing metadata.id")
        ident = metadata["id"]
        if uuid_ids:
            ident = normalized(ident, kind)
        if ident in result:
            fail(f"{kind}: duplicate resource {ident}")
        result[ident] = resource
    return result


def metadata_strings(resource, field, where):
    value = resource.get("metadata", {}).get(field)
    if value is None:
        return None
    if not isinstance(value, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()):
        fail(f"{where}: invalid metadata.{field}")
    return value


def labels(resource, where):
    return metadata_strings(resource, "labels", where) or {}


def inventory_hosts():
    docs = yaml_documents(INVENTORY)
    if len(docs) != 1:
        fail("inventory must contain one document")
    try:
        hosts = docs[0]["all"]["children"]["idracs"]["hosts"]
    except (KeyError, TypeError):
        fail("inventory has no idracs hosts")
    if not isinstance(hosts, dict):
        fail("inventory idracs hosts must be a mapping")
    by_uuid = {}
    for host, data in hosts.items():
        if not isinstance(host, str) or not isinstance(data, dict):
            fail("invalid inventory host")
        raw = data.get("idrac_system_uuid")
        if "omni_placement" in data and (raw is None or data.get("idrac_model") != "R640"):
            fail("omni_placement requires an inventoried R640 with idrac_system_uuid")
        if raw is None:
            if data.get("idrac_model") == "R640":
                fail("inventory R640 is missing idrac_system_uuid")
            continue
        ident = normalized(raw, "inventory")
        if ident in by_uuid:
            fail(f"inventory UUID {ident} occurs more than once")
        by_uuid[ident] = (host, data)
    return by_uuid


def reviewed_classes():
    resources = yaml_documents(OMNI / "machine-classes.yaml")
    classes = indexed(resources, "machine classes")
    if set(classes) != set(CLASS_NAMES.values()):
        fail("reviewed classes must contain exactly the two approved class IDs")
    for role, name in CLASS_NAMES.items():
        resource = classes[name]
        if resource.get("metadata") != {
            "id": name, "namespace": "default", "type": "MachineClasses.omni.sidero.dev"
        } or set(resource) != {"metadata", "spec"}:
            fail(f"{name}: unexpected metadata")
        operator = "=" if role == "control-plane" else "!="
        expected = f"{MANUFACTURER} = dell, {MODEL} = poweredge-r640, {PLACEMENT} {operator} control-plane"
        if resource.get("spec") != {"matchlabels": [expected]}:
            fail(f"{name}: selector differs from approved AND selector")
    return classes


def omni_get(kind, context, selector=None):
    args = ["omnictl"]
    if context:
        args += ["--context", context]
    args += ["get", kind, "-o", "yaml"]
    if selector:
        args += ["--selector", selector]
    text = run(args)
    if not text.strip():
        return []
    # COSI metadata is string-valued; omnictl's JSON output coerces YAML
    # scalars such as valueless flags and numeric-looking label values.
    expression = ('(select(.metadata.labels != null) | .metadata.labels[]) tag = "!!str" | '
                  '(select(.metadata.annotations != null) | .metadata.annotations[]) tag = "!!str"')
    return documents(run(["yq", "-o=json", "-I=0", expression, "-"], input=text), f"omnictl get {kind}")


def evidence(selected, cp):
    with tempfile.TemporaryDirectory(prefix="omni-evidence-") as directory:
        variables = json.dumps({"omni_evidence_dir": directory, "omni_control_plane_uuid": cp})
        env = os.environ.copy()
        env["SOPS_AGE_KEY_CMD"] = "age-plugin-yubikey --identity"
        run(["ansible-playbook", "-i", "idrac-inventory.yml", "--limit",
             ",".join(host for host, _ in selected.values()), "--check", "-e", variables,
             "idrac-omni-evidence.yml"], cwd=ROOT / "ansible", env=env, private=True)
        return {ident: read_json(Path(directory) / f"{ident}.json") for ident in selected}


def install_target(resource, host):
    spec = resource.get("spec", {})
    path = spec.get("disk")
    if not isinstance(path, str) or not path.startswith("/dev/") or not any(
        disk.get("devpath") == path and disk.get("selectable") is True
        for disk in spec.get("disks", ())
    ):
        fail(f"{host}: Omni has no selectable install target; inspect MachineInstallDiskStatus")
    return path


def matches(actual, role):
    if actual.get(MANUFACTURER) != "dell" or actual.get(MODEL) != "poweredge-r640":
        return False
    return (actual.get(PLACEMENT) == "control-plane") == (role == "control-plane")


def stale_placements(ids, statuses, existing):
    return sorted(
        ident for ident in ids if any(
            PLACEMENT in labels(resources.get(ident, {}), f"{ident} {kind}")
            for kind, resources in (("MachineStatus", statuses), ("MachineLabels", existing))
        )
    )


def check_identity(ident, item):
    if not isinstance(item, dict) or item.get("uuid") != ident:
        fail(f"{ident}: Redfish UUID mismatch")
    manufacturer = item.get("manufacturer")
    if not isinstance(manufacturer, str) or "dell" not in manufacturer.lower() or item.get("model") != "PowerEdge R640":
        fail(f"{ident}: Redfish manufacturer/model mismatch")


def check_metadata(resource, where):
    metadata = resource.get("metadata", {})
    if metadata.get("owner") or metadata.get("finalizers") or metadata.get("phase", "running") not in ("running", "Running", ""):
        fail(f"{where}: owned, finalized, or non-running resource requires explicit investigation")
    annotations = metadata_strings(resource, "annotations", where) or {}
    if set(annotations) - {PLATFORM_LABELS_INITIALIZED} or annotations.get(PLATFORM_LABELS_INITIALIZED, "") != "":
        fail(f"{where}: unreviewed annotations; inspect and resolve before applying")
    return annotations


def progress(message):
    print(message, file=sys.stderr, flush=True)


def class_spec(resource):
    spec = resource.get("spec")
    if isinstance(spec, dict) and "autoprovision" in spec and spec["autoprovision"] is None:
        return {key: value for key, value in spec.items() if key != "autoprovision"}
    return spec


def assignment(status, ident):
    spec = status.get("spec", {})
    if not isinstance(spec, dict):
        fail(f"{ident}: invalid MachineStatus spec")
    effective = labels(status, f"{ident} MachineStatus")
    cluster = spec.get("cluster") or ""
    label_cluster = effective.get("omni.sidero.dev/cluster", "")
    if not isinstance(cluster, str) or not isinstance(label_cluster, str):
        fail(f"{ident}: invalid cluster assignment")
    if cluster and label_cluster and cluster != label_cluster:
        fail(f"{ident}: inconsistent cluster assignment")
    cluster = cluster or label_cluster
    raw_role = spec.get("role")
    roles = {None: None, "": None, "NONE": None, 0: None,
             "CONTROL_PLANE": "control-plane", 1: "control-plane",
             "WORKER": "worker", 2: "worker"}
    try:
        role = roles[raw_role]
    except (KeyError, TypeError):
        fail(f"{ident}: unknown MachineStatus role")
    role_labels = [role for role, key in (
        ("control-plane", "omni.sidero.dev/role-controlplane"),
        ("worker", "omni.sidero.dev/role-worker"),
    ) if key in effective]
    if len(role_labels) > 1 or (role and role_labels and role != role_labels[0]):
        fail(f"{ident}: inconsistent machine role")
    role = role or (role_labels[0] if role_labels else None)
    if bool(cluster) != bool(role) or ("omni.sidero.dev/machine-set" in effective and not cluster):
        fail(f"{ident}: incomplete machine assignment")
    return cluster, role


def review_fields(resource, *, redact=False):
    metadata = resource["metadata"]
    spec = class_spec(resource) if metadata["type"] == "MachineClasses.omni.sidero.dev" else resource.get("spec")
    fields = {"spec": {} if spec is None else spec}
    if metadata.get("labels"):
        fields["labels"] = dict(metadata["labels"])
        if redact and RETIRED_SERVICE_TAG in fields["labels"]:
            fields["labels"][RETIRED_SERVICE_TAG] = "<redacted>"
    if metadata.get("annotations"):
        fields["annotations"] = metadata["annotations"]
    return fields


def changed(current, desired):
    return current is None or review_fields(current) != review_fields(desired)


def plan_text(changes):
    return "".join("---\n" + json.dumps(resource, indent=2, sort_keys=True) + "\n"
                   for _, resource in changes)


def review_text(changes):
    def body(resource):
        return json.dumps(review_fields(resource, redact=True), indent=2, sort_keys=True).splitlines(keepends=True)

    sections = []
    for current, desired in changes:
        metadata = desired["metadata"]
        name = f"{metadata['type'].split('.')[0]}/{metadata['id']}"
        before = body(current) if current else []
        after = body(desired)
        action = "Create" if current is None else "Update" if changed(current, desired) else "Unchanged"
        # The version also detects intervening writes with no visible field diff.
        version = f" (live version {current['metadata'].get('version', 'unknown')})" if current else ""
        diff = unified_diff(before, after, fromfile=f"{name} (live)", tofile=f"{name} (desired)")
        sections.append(f"{action} {name}{version}\n" + "".join(diff))
    return "\n\n".join(sections)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preview", "verify"))
    parser.add_argument("--context", help="Omni context for all reads")
    parser.add_argument("--cluster", help="target cluster for validating allocated machines")
    parser.add_argument("--apply-file", type=Path, help="write only changed resources during preview")
    parser.add_argument("--review-file", type=Path, help="write a plain unified diff during preview")
    args = parser.parse_args()
    if (args.review_file or args.apply_file) and args.command != "preview":
        parser.error("--review-file and --apply-file require preview")
    if args.cluster is not None and not args.cluster.strip():
        parser.error("--cluster must not be empty")
    if args.review_file and args.apply_file and args.review_file == args.apply_file:
        parser.error("--review-file and --apply-file must be different paths")
    progress("Checking inventory and machine-class definitions...")
    classes = reviewed_classes()
    hosts = inventory_hosts()
    control_planes = set()
    for ident, (_, data) in hosts.items():
        if "omni_placement" in data:
            if data["omni_placement"] != "control-plane":
                fail(f"{ident}: omit omni_placement for workers; only control-plane may be set")
            control_planes.add(ident)
    if len(control_planes) != 1:
        fail("exactly one explicitly approved control-plane UUID is required; no output generated")
    cp = next(iter(control_planes))

    progress("Reading Omni machine status, labels, classes, and install disks...")
    queries = (
        ("machinestatus", "machine statuses", True),
        ("machinelabels", "machine labels", True),
        ("machineclass", "machine classes", False),
        ("machineinstalldiskstatuses", "machine install disk statuses", True),
    )
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        statuses, existing, persisted, install_disks = pool.map(
            lambda query: indexed(omni_get(query[0], args.context), query[1], query[2]), queries
        )
    selected = {ident: pair for ident, pair in hosts.items() if pair[1].get("idrac_model") == "R640" and ident in statuses}
    stale = stale_placements((statuses.keys() | existing.keys()) - selected.keys(), statuses, existing)
    if stale:
        fail(f"stale placement on unverifiable machines {stale}; review explicit removal before provisioning")
    if cp not in selected:
        fail(f"reviewed control plane {cp} is not enrolled in Omni")
    expected_members = {"control-plane": control_planes, "worker": selected.keys() - control_planes}
    for ident in selected.keys() & existing.keys():
        if statuses[ident]["metadata"]["id"] != existing[ident]["metadata"]["id"]:
            fail(f"{ident}: MachineLabels ID casing does not exactly match its MachineStatus; reconcile explicitly")
    progress(f"Verifying Redfish identity and readiness for {len(selected)} enrolled machines...")
    try:
        proof = evidence(selected, cp)
    except Stop as exc:
        stale = stale_placements(selected, statuses, existing)
        notice = f" Possibly stale placement for {stale}; review explicit removal before provisioning." if stale else ""
        fail(f"Redfish preflight failed. Inspect the read-only evidence workflow for details.{notice} {exc}")
    desired = {}
    for ident in selected:
        item = proof[ident]
        try:
            check_identity(ident, item)
        except Stop as exc:
            stale = stale_placements([ident], statuses, existing)
            notice = " Existing placement is stale; review explicit removal before provisioning." if stale else ""
            fail(f"{exc}.{notice}")
        cluster, role = assignment(statuses[ident], ident)
        if ident == cp and cluster:
            if not args.cluster or cluster != args.cluster or role != "control-plane":
                fail(f"{ident}: allocated control plane does not belong to the target cluster in the control-plane role")
        elif ident != cp and cluster and cluster == args.cluster and role != "worker":
            fail(f"{ident}: allocated target-cluster worker has a different role")
        if ident == cp:
            status = statuses[ident]
            effective = labels(status, f"{ident} MachineStatus")
            required = {f"omni.sidero.dev/{suffix}" for suffix in ("available", "ready-to-use", "reporting-events")}
            if not cluster:
                if (not required <= effective.keys() or "evicted" in effective
                        or "omni.sidero.dev/no-manual-allocation" in effective
                        or status.get("spec", {}).get("connected") is not True
                        or status.get("spec", {}).get("maintenance") is not True):
                    fail(f"{ident}: control plane is not connected in maintenance mode and eligible for manual Omni allocation")
                target = install_target(install_disks.get(ident, {}), "control plane")
                print(f"Control-plane Omni install target: {target}", file=sys.stderr)
            warning = item.get("power_warning")
            if warning is not None:
                if not isinstance(warning, str):
                    fail("control plane: invalid power warning")
                print(f"warning: control plane: {warning}", file=sys.stderr)
        desired_labels = {MANUFACTURER: "dell", MODEL: "poweredge-r640"}
        if ident == cp:
            desired_labels[PLACEMENT] = "control-plane"
        current = labels(existing.get(ident, {}), f"{ident} MachineLabels")
        if set(current) - PUBLIC_LABELS - {RETIRED_SERVICE_TAG}:
            fail(f"{ident}: existing MachineLabels contain unapproved keys; review removal explicitly")
        if ident in existing:
            check_metadata(existing[ident], f"{ident} MachineLabels")
        desired[ident] = desired_labels

    # MachineStatus labels are the effective selector inputs, including overlays.
    # Before apply, replace only the reviewed MachineLabels keys in the simulation;
    # reject conflicting effective placement on unverifiable machines.
    for ident, status in statuses.items():
        effective = dict(labels(status, f"{ident} MachineStatus"))
        image_labels = status.get("spec", {}).get("imagelabels") or {}
        if PLACEMENT in image_labels:
            fail(f"{ident}: placement in boot-media labels is outside repo ownership; remove it explicitly")
        if ident in desired:
            old = labels(existing.get(ident, {}), "MachineLabels")
            # Other user labels must not persist via boot media or an overlay.
            for key in image_labels.keys() | effective.keys():
                if key in PUBLIC_LABELS or key.startswith("omni.sidero.dev/"):
                    continue
                if (key == RETIRED_SERVICE_TAG and args.command == "preview"
                        and key not in image_labels
                        and key in old and effective[key] == old[key]):
                    continue
                fail(f"{ident}: effective labels include an unapproved key; review its source before applying")
            if args.command == "preview":
                for key in PUBLIC_LABELS:
                    if key in effective and (key not in old or effective[key] != old[key]):
                        fail(f"{ident}: effective {key} is not represented by MachineLabels; explicitly remove the conflicting overlay")
                for key in old:
                    effective.pop(key, None)
                effective.update(desired[ident])
        for role in CLASS_NAMES:
            if matches(effective, role) and ident not in expected_members[role]:
                fail(f"{ident}: effective labels unexpectedly match {role}; review their source")
    for name in CLASS_NAMES.values():
        if name in persisted:
            check_metadata(persisted[name], name)
            if labels(persisted[name], name):
                fail(f"{name}: existing class labels are not represented in reviewed class")
    if args.command == "verify":
        progress("Checking persisted labels and class membership...")
        for role, name in CLASS_NAMES.items():
            actual = persisted.get(name)
            if actual is None or class_spec(actual) != class_spec(classes[name]):
                fail(f"{name}: persisted class does not match reviewed class")
        for ident, want in desired.items():
            if ident not in existing or labels(existing[ident], f"{ident} MachineLabels") != want:
                fail(f"{ident}: persisted MachineLabels differ from reviewed labels")
        for role, name in CLASS_NAMES.items():
            selector = classes[name]["spec"]["matchlabels"][0]
            actual = set(indexed(omni_get("machinestatus", args.context, selector), f"{name} selector results", True))
            expected = expected_members[role]
            if actual != expected:
                fail(f"{role}: effective membership differs: expected {sorted(expected)}, got {sorted(actual)}")
        print("verified reviewed machine classes, labels, and effective membership", file=sys.stderr)
        return
    changes = []
    for name, resource in classes.items():
        resource = dict(resource)
        resource["metadata"] = dict(resource["metadata"])
        annotations = check_metadata(persisted[name], name) if name in persisted else None
        if annotations:
            resource["metadata"]["annotations"] = annotations
        changes.append((persisted.get(name), resource))
    for ident, values in sorted(desired.items()):
        metadata = {"namespace": "default", "type": "MachineLabels.omni.sidero.dev",
                    "id": statuses[ident]["metadata"]["id"], "labels": values}
        annotations = check_metadata(existing[ident], f"{ident} MachineLabels") if ident in existing else None
        if annotations:
            metadata["annotations"] = annotations
        changes.append((existing.get(ident), {"metadata": metadata, "spec": {}}))
    if args.review_file:
        args.review_file.write_text(review_text(changes), encoding="utf-8")
    if args.apply_file:
        args.apply_file.write_text(plan_text([(current, resource) for current, resource in changes
                                              if changed(current, resource)]), encoding="utf-8")
    progress(f"Prepared {len(desired)} machine label resources and {len(classes)} machine classes.")
    sys.stdout.write(plan_text(changes))


if __name__ == "__main__":
    try:
        main()
    except Stop as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

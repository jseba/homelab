#!/usr/bin/env python3
"""Idempotently seed Nautobot with canonical U9-U18 rack elevation data from ansible/k8s-inventory.yml."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INVENTORY = REPO_ROOT / "ansible" / "k8s-inventory.yml"

DJANGO_SEED_SCRIPT = r"""
import json
import os
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from nautobot.dcim.models import Device, DeviceType, Interface, Location, LocationType, Manufacturer, Platform, Rack
from nautobot.extras.models import Role, Status
from nautobot.ipam.models import IPAddress, IPAddressToInterface, Namespace, Prefix, VLAN

data = json.loads(os.environ["NAUTOBOT_RACK_SEED_JSON"])

with transaction.atomic():
    active = Status.objects.get(name="Active")
    ct_device = ContentType.objects.get_for_model(Device)
    ct_rack = ContentType.objects.get_for_model(Rack)
    ct_prefix = ContentType.objects.get_for_model(Prefix)
    ct_vlan = ContentType.objects.get_for_model(VLAN)
    ct_iface = ContentType.objects.get_for_model(Interface)
    ct_ip = ContentType.objects.get_for_model(IPAddress)

    loc_type, _ = LocationType.objects.get_or_create(name="Site")
    loc_type.content_types.add(ct_device, ct_rack, ct_prefix, ct_vlan)

    location, _ = Location.objects.get_or_create(
        name="Homelab",
        location_type=loc_type,
        defaults={"status": active},
    )

    rack, _ = Rack.objects.update_or_create(
        name="Rack-01",
        location=location,
        defaults={"status": active, "u_height": 42, "desc_units": False},
    )

    manufacturer, _ = Manufacturer.objects.get_or_create(name="Dell")
    platform, _ = Platform.objects.get_or_create(
        name="openSUSE Leap Micro 6.2",
        defaults={"manufacturer": manufacturer},
    )

    model_map = {
        "R640": ("PowerEdge R640", 1),
        "R740XD": ("PowerEdge R740xd", 2),
    }
    device_types = {}
    for key, (model_name, u_height) in model_map.items():
        dt, _ = DeviceType.objects.update_or_create(
            manufacturer=manufacturer,
            model=model_name,
            defaults={"u_height": u_height, "is_full_depth": True},
        )
        device_types[key] = dt

    role_defs = {
        "control-plane": ("Control Plane", "2196f3"),
        "elastic-worker": ("Elastic Worker", "4caf50"),
        "storage-ssd": ("SSD Storage", "ff9800"),
        "storage-hdd": ("HDD Storage", "9c27b0"),
    }
    roles = {}
    for key, (role_name, color) in role_defs.items():
        role, _ = Role.objects.get_or_create(name=role_name, defaults={"color": color})
        role.content_types.add(ct_device)
        roles[key] = role

    ns = Namespace.objects.get(name="Global")
    mgmt_prefix, _ = Prefix.objects.get_or_create(
        network="172.16.80.0",
        prefix_length=24,
        namespace=ns,
        defaults={"status": active, "type": "network", "location": location, "description": "Kubernetes bare-metal management/node network"},
    )
    vlan240, _ = VLAN.objects.get_or_create(
        vid=240,
        location=location,
        defaults={"name": "Storage-VLAN-240", "status": active, "description": "DRBD/LINSTOR storage replication VLAN"},
    )
    stor_prefix, _ = Prefix.objects.get_or_create(
        network="192.168.240.0",
        prefix_length=24,
        namespace=ns,
        defaults={"status": active, "type": "network", "location": location, "vlan": vlan240, "description": "DRBD/LINSTOR storage replication network"},
    )

    seeded = []
    for node in data["nodes"]:
        device, _ = Device.objects.update_or_create(
            name=node["hostname"],
            defaults={
                "device_type": device_types[node["chassis_model"]],
                "role": roles[node["role"]],
                "platform": platform,
                "location": location,
                "rack": rack,
                "position": node["rack_u"],
                "face": "front",
                "serial": node["service_tag"],
                "status": active,
            },
        )
        mgmt_if, _ = Interface.objects.update_or_create(
            device=device,
            name=node["uplink_interface"],
            defaults={
                "type": "25gbase-x-sfp28",
                "status": active,
                "mac_address": node["boot_mac"],
            },
        )
        mgmt_ip, _ = IPAddress.objects.get_or_create(
            address=f"{node['ansible_host']}/24",
            parent=mgmt_prefix,
            defaults={"status": active, "dns_name": f"{node['hostname']}.int.jseba.dev"},
        )
        IPAddressToInterface.objects.get_or_create(ip_address=mgmt_ip, interface=mgmt_if)
        if device.primary_ip4_id != mgmt_ip.id:
            device.primary_ip4 = mgmt_ip
            device.save()

        stor_if, _ = Interface.objects.update_or_create(
            device=device,
            name=node["storage_vlan_interface"],
            defaults={
                "type": "virtual",
                "status": active,
                "parent_interface": mgmt_if,
            },
        )
        stor_ip, _ = IPAddress.objects.get_or_create(
            address=f"{node['storage_vlan_ipv4']}/24",
            parent=stor_prefix,
            defaults={"status": active},
        )
        IPAddressToInterface.objects.get_or_create(ip_address=stor_ip, interface=stor_if)
        seeded.append((device.name, device.position, device.device_type.u_height, device.serial, str(device.primary_ip4), node["storage_vlan_ipv4"]))

print(json.dumps({"rack": rack.name, "location": location.name, "devices": sorted(seeded, key=lambda r: r[1])}, indent=2))
"""


def build_seed_payload(inventory_path: Path) -> dict:
    raw = subprocess.check_output(["yq", "-o=json", ".", str(inventory_path)], text=True)
    inv = json.loads(raw)
    k8s_nodes = inv["all"]["children"]["k8s_nodes"]
    hosts = k8s_nodes["hosts"]
    groups = k8s_nodes["children"]

    role_by_host: dict[str, str] = {}
    for group_name, role in (
        ("k8s_cp", "control-plane"),
        ("k8s_worker_elastic", "elastic-worker"),
        ("k8s_storage_ssd", "storage-ssd"),
        ("k8s_storage_hdd", "storage-hdd"),
    ):
        for host in groups[group_name]["hosts"]:
            role_by_host[host] = role

    nodes = []
    for hostname, meta in hosts.items():
        idrac_host = meta["idrac_host"]
        service_tag = idrac_host.removeprefix("idrac-")
        nodes.append(
            {
                "hostname": hostname,
                "service_tag": service_tag,
                "chassis_model": meta["chassis_model"],
                "rack_u": int(meta["rack_u"]),
                "rack_height_u": int(meta["rack_height_u"]),
                "role": role_by_host[hostname],
                "ansible_host": meta["ansible_host"],
                "boot_mac": meta["boot_mac"],
                "uplink_interface": meta["uplink_interface"],
                "storage_vlan_interface": meta["storage_vlan_interface"],
                "storage_vlan_ipv4": meta["storage_vlan_ipv4"],
            }
        )
    nodes.sort(key=lambda n: n["rack_u"])
    return {"nodes": nodes}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    parser.add_argument("--context", default="k8s-admin")
    parser.add_argument("--namespace", default="nautobot")
    parser.add_argument("--dry-run", action="store_true", help="Print payload JSON without contacting Nautobot")
    args = parser.parse_args()

    payload = build_seed_payload(args.inventory)
    if args.dry_run:
        print(json.dumps(payload, indent=2))
        return 0

    payload_json = json.dumps(payload)
    cmd = [
        "kubectl",
        "--context",
        args.context,
        "-n",
        args.namespace,
        "exec",
        "-i",
        "deployment/nautobot-default",
        "--",
        "env",
        f"NAUTOBOT_RACK_SEED_JSON={payload_json}",
        "nautobot-server",
        "shell",
    ]
    res = subprocess.run(cmd, input=DJANGO_SEED_SCRIPT, text=True, check=True)
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())

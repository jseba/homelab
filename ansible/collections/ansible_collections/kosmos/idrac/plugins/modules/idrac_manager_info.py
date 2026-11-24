#!/usr/bin/python
"""Read the five owned iDRAC Manager values and optionally plan reconciliation."""

DOCUMENTATION = r'''
module: idrac_manager_info
short_description: Read and compare the reviewed iDRAC Manager time and NTP settings
version_added: '1.0.0'
description:
  - Reads the authenticated Manager and resolves its advertised English attribute registry.
  - Returns only the five owned, explicitly writable time and NTP values.
  - When a reviewed baseline is supplied, also returns the diff and changed-only values for a separate writer.
  - Never writes to the controller or to the baseline file.
author: Kosmos maintainers
options:
  host:
    description: Inventory IPv4 address of the iDRAC.
    required: true
    type: str
  password:
    description: Password for the existing automation account.
    required: true
    type: str
  inventory_hostname:
    description: Inventory hostname containing the expected service tag.
    required: true
    type: str
  model:
    description: Expected PowerEdge model.
    required: true
    type: str
    choices: [R640, R740XD]
  validate_certs:
    description: Validate the controller TLS certificate.
    type: bool
    default: true
  ca_path:
    description: Optional PEM CA for controller TLS.
    type: path
  baseline_path:
    description: Optional non-symlink reviewed JSON file on the Ansible controller.
    type: path
attributes:
  check_mode:
    support: full
'''

EXAMPLES = r'''
- name: Read only the five owned Manager values
  kosmos.idrac.idrac_manager_info:
    host: '{{ ansible_host }}'
    password: '{{ idrac_connection_password }}'
    inventory_hostname: '{{ inventory_hostname }}'
    model: '{{ idrac_model }}'
'''

RETURN = r'''
current:
  description: Independently observed owned values as a string map.
  returned: success
  type: dict
desired:
  description: Validated copy of the reviewed baseline.
  returned: when baseline_path is supplied
  type: dict
changes:
  description: Only owned values whose desired value differs from the live value.
  returned: when baseline_path is supplied
  type: dict
diff:
  description: Current and desired owned values for each difference.
  returned: when baseline_path is supplied
  type: dict
converged:
  description: Whether all five live values match the baseline.
  returned: when baseline_path is supplied
  type: bool
'''

import json
import os
import re
import stat

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kosmos.idrac.plugins.module_utils import policy
from ansible_collections.kosmos.idrac.plugins.module_utils.redfish import MANAGER, SYSTEM, RedfishClient


ATTRIBUTES = MANAGER + "/Oem/Dell/DellAttributes/iDRAC.Embedded.1"
REGISTRIES = "/redfish/v1/Registries"
NATIVE_REGISTRY = REGISTRIES + "/ManagerAttributeRegistry"


def _open_regular(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        policy.require(stat.S_ISREG(os.fstat(fd).st_mode))
    except (OSError, policy.PolicyError):
        os.close(fd)
        raise
    return fd


def _read_baseline(path):
    with open(path, encoding="utf-8", opener=_open_regular) as stream:
        values = json.load(stream)
    policy.require(isinstance(values, dict) and values.keys() == set(policy.BASELINE_KEYS))
    policy.require(all(isinstance(value, str) for value in values.values()))
    return values


def _observe(get, hostname, model, for_native_writer):
    policy.require(re.fullmatch(r"idrac-[A-Za-z0-9]{7}", hostname))
    manager = get(MANAGER)
    system = get(SYSTEM)
    policy.manager({"status": 200, "json": manager})
    policy.identity({"status": 200, "json": system}, hostname)
    policy.require(isinstance(system.get("Model"), str)
                   and system["Model"].casefold() == ("PowerEdge " + model).casefold())

    if for_native_writer:
        advertised = manager["Links"]["Oem"]["Dell"]["DellAttributes"]
        policy.require(isinstance(advertised, list) and all(isinstance(link, dict) for link in advertised))
        links = [policy.path(link) for link in advertised]
        # The pinned writer indexes this collection by the final path segment.
        policy.require({link for link in links if link.endswith("/iDRAC.Embedded.1")} == {ATTRIBUTES})

    attributes = get(ATTRIBUTES)
    identifier = policy.registry_id(attributes)
    metadata_path = policy.registry_metadata_uri(get(REGISTRIES), identifier)
    if for_native_writer:
        policy.require(metadata_path == NATIVE_REGISTRY)
    metadata = get(metadata_path)
    registry_path = policy.registry_uri(metadata, identifier)
    if for_native_writer:
        # OpenManage reads the last location, not necessarily the English one.
        for location in metadata["Location"]:
            policy.path(location.get("Uri"))
    return policy.baseline(attributes, get(registry_path))


def main():
    module = AnsibleModule(
        argument_spec=dict(
            host=dict(type="str", required=True),
            password=dict(type="str", required=True, no_log=True),
            inventory_hostname=dict(type="str", required=True),
            model=dict(type="str", required=True, choices=["R640", "R740XD"]),
            validate_certs=dict(type="bool", default=True),
            ca_path=dict(type="path"),
            baseline_path=dict(type="path"),
        ),
        supports_check_mode=True,
    )
    params = module.params
    path = params["baseline_path"]
    try:
        desired = _read_baseline(path) if path is not None else None
    except (OSError, ValueError):
        module.fail_json(msg="A reviewed regular baseline file must contain exactly the five owned string values.")

    try:
        redfish = RedfishClient(params["host"], params["password"], params["validate_certs"], params["ca_path"])
        current = _observe(redfish.get, params["inventory_hostname"], params["model"], desired is not None)
    except (ValueError, KeyError, TypeError, AttributeError):
        module.fail_json(msg="Could not validate Manager identity, advertised registry, or the five live values.")

    if desired is None:
        module.exit_json(changed=False, current=current)
    changes = {key: value for key, value in desired.items() if value != current[key]}
    diff = {key: {"current": current[key], "desired": value} for key, value in changes.items()}
    module.exit_json(changed=False, current=current, desired=desired, changes=changes,
                     diff=diff, converged=not changes)


if __name__ == "__main__":
    main()

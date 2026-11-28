#!/usr/bin/python
"""Reconcile one reviewed BIOS or persistent boot-order stage."""

DOCUMENTATION = r'''
module: idrac_settings
short_description: Reconcile a reviewed persistent settings stage
version_added: '1.0.0'
description:
  - Reads current and pending settings and verifies the exact physical host.
  - On apply, owns staging, job tracking, explicit reset and live verification.
  - Inspection and check mode do not write to the controller.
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
  service_tag:
    description: Expected physical service tag.
    required: true
    type: str
  model:
    description: Expected server model.
    type: str
    choices: [R640, R740XD]
    default: R640
  system_uuid:
    description: Expected ComputerSystem UUID.
    required: true
    type: str
  nic:
    description: Expected firmware NIC identifier.
    required: true
    type: str
  mac:
    description: Expected physical MAC address of the selected host NIC.
    required: true
    type: str
  validate_certs:
    description: Validate the controller TLS certificate.
    type: bool
    default: true
  ca_path:
    description: Optional PEM CA for controller TLS.
    type: path
  stage:
    description: Persistent settings stage to reconcile.
    required: true
    type: str
    choices: [bios, order]
  bios_attributes:
    description: Reviewed BIOS attribute map for the BIOS stage.
    type: dict
  boot_order:
    description: Complete reviewed boot reference list for the order stage.
    type: list
    elements: raw
  action:
    description: Inspect or explicitly apply the reviewed policy.
    type: str
    choices: [inspect, apply]
    default: inspect
  allow_reboot:
    description: Authorize the selected reset before staging any drift.
    type: bool
    default: false
  reset_type:
    description: Exact host reset to request, without fallback.
    type: str
    choices: [GracefulRestart, ForceRestart]
    default: GracefulRestart
  http_boot:
    description: Explicitly allow arming one-time HTTP for R640 enrollment only.
    type: bool
    default: false
  allow_diskless:
    description: Allow a reviewed boot order without an enumerated disk.
    type: bool
    default: false
  existing_job_id:
    description: Exact scheduled job explicitly authorized for adoption.
    type: str
    default: ''
  requeue_job_id:
    description: Exact scheduled BIOS job explicitly authorized for replacement.
    type: str
    default: ''
  readiness_timeout:
    description: Seconds to wait for readiness, job discovery or Task completion.
    type: int
    default: 120
  job_timeout:
    description: Seconds to wait for Job completion after reset.
    type: int
    default: 1800
  poll_interval:
    description: Seconds between observations.
    type: int
    default: 5
attributes:
  check_mode:
    support: full
'''

EXAMPLES = r'''
- name: Inspect one reviewed BIOS policy without writing
  kosmos.idrac.idrac_settings:
    host: '{{ ansible_host }}'
    password: '{{ idrac_connection_password }}'
    service_tag: '{{ inventory_hostname[6:] }}'
    system_uuid: '{{ idrac_system_uuid }}'
    nic: '{{ idrac_boot_nic }}'
    mac: '{{ idrac_boot_mac }}'
    stage: bios
    bios_attributes: '{{ idrac_bios_attributes }}'
'''

RETURN = r'''
converged:
  description: Fresh active values match the reviewed policy and pending work is clear.
  returned: success
  type: bool
diff:
  description: Reviewed differences observed before applying changes.
  returned: success
  type: dict
job_id:
  description: Exact configuration job when known, or an empty string.
  returned: always
  type: str
reset_requested:
  description: Whether the module attempted the authorized host reset.
  returned: always
  type: bool
'''

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kosmos.idrac.plugins.module_utils.device import SettingsDevice
from ansible_collections.kosmos.idrac.plugins.module_utils.lifecycle import LifecycleError, reconcile
from ansible_collections.kosmos.idrac.plugins.module_utils.redfish import DeviceError


def main():
    module = AnsibleModule(
        argument_spec=dict(
            host=dict(type='str', required=True),
            password=dict(type='str', required=True, no_log=True),
            service_tag=dict(type='str', required=True),
            model=dict(type='str', choices=['R640', 'R740XD'], default='R640'),
            system_uuid=dict(type='str', required=True),
            nic=dict(type='str', required=True),
            mac=dict(type='str', required=True),
            validate_certs=dict(type='bool', default=True),
            ca_path=dict(type='path'),
            stage=dict(type='str', required=True, choices=['bios', 'order']),
            bios_attributes=dict(type='dict'),
            boot_order=dict(type='list', elements='raw'),
            action=dict(type='str', choices=['inspect', 'apply'], default='inspect'),
            allow_reboot=dict(type='bool', default=False),
            reset_type=dict(type='str', choices=['GracefulRestart', 'ForceRestart'], default='GracefulRestart'),
            http_boot=dict(type='bool', default=False),
            allow_diskless=dict(type='bool', default=False),
            existing_job_id=dict(type='str', default=''),
            requeue_job_id=dict(type='str', default=''),
            readiness_timeout=dict(type='int', default=120),
            job_timeout=dict(type='int', default=1800),
            poll_interval=dict(type='int', default=5),
        ),
        required_if=[('stage', 'bios', ('bios_attributes',)), ('stage', 'order', ('boot_order',))],
        mutually_exclusive=[('bios_attributes', 'boot_order')],
        supports_check_mode=True,
    )
    p = module.params
    if p['model'] != 'R640' and p['http_boot']:
        module.fail_json(msg='One-time HTTP enrollment is only supported on R640',
                         phase='connection inputs', job_id='', reset_requested=False, changed=False)
    try:
        device = SettingsDevice(p['host'], p['password'], p['service_tag'], p['system_uuid'],
                                p['nic'], p['mac'], validate_certs=p['validate_certs'],
                                ca_path=p['ca_path'], model=p['model'])
        result = reconcile(
            device, stage=p['stage'], desired=p['bios_attributes'] if p['stage'] == 'bios' else p['boot_order'],
            apply=(p['action'] == 'apply'), check_mode=module.check_mode,
            allow_reboot=p['allow_reboot'], reset_type=p['reset_type'], http_boot=p['http_boot'],
            existing_job_id=p['existing_job_id'], requeue_job_id=p['requeue_job_id'],
            allow_diskless=p['allow_diskless'], readiness_timeout=p['readiness_timeout'],
            job_timeout=p['job_timeout'], poll_interval=p['poll_interval'],
        )
    except LifecycleError as error:
        module.fail_json(msg=str(error), phase=error.phase, job_id=error.job_id,
                         reset_requested=error.reset_requested, changed=error.changed)
    except DeviceError as error:
        module.fail_json(msg=str(error), phase='connection inputs', job_id='', reset_requested=False)
    module.exit_json(**result)


if __name__ == '__main__':
    main()

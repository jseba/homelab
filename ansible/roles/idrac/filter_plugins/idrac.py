"""Legacy Ansible filter adapters for the shared iDRAC policy."""
from functools import wraps

from ansible.errors import AnsibleFilterError
from ansible_collections.kosmos.idrac.plugins.module_utils import policy


def _adapt(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except policy.PolicyError as error:
            raise AnsibleFilterError(str(error)) from error
    return wrapped


class FilterModule:
    def filters(self):
        return {
            "idrac_preflight": _adapt(policy.preflight),
            "idrac_path": _adapt(policy.path),
            "idrac_manager_valid": _adapt(policy.manager),
            "idrac_identity_valid": _adapt(policy.identity),
            "idrac_member_links": _adapt(policy.members),
            "idrac_accounts": _adapt(policy.accounts),
            "idrac_account": _adapt(policy.account),
            "idrac_account_matches": _adapt(policy.account_matches),
            "idrac_passwords_ready": _adapt(policy.passwords_ready),
            "idrac_registry_id": _adapt(policy.registry_id),
            "idrac_registry_metadata_uri": _adapt(policy.registry_metadata_uri),
            "idrac_registry_uri": _adapt(policy.registry_uri),
            "idrac_baseline": _adapt(policy.baseline),
            "idrac_boot_order": _adapt(policy.boot_order),
        }

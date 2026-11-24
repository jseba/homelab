"""Authenticated iDRAC Redfish requests restricted to the inventory address."""
from ipaddress import IPv4Address
import json
from urllib.error import HTTPError

from ansible.module_utils.urls import open_url
from ansible_collections.kosmos.idrac.plugins.module_utils import policy

MANAGER = "/redfish/v1/Managers/iDRAC.Embedded.1"
SYSTEM = "/redfish/v1/Systems/System.Embedded.1"


class DeviceError(policy.PolicyError):
    """A sanitized connection or response failure."""


class RedfishClient:
    def __init__(self, host, password, validate_certs=True, ca_path=None):
        try:
            self.origin = "https://" + str(IPv4Address(host))
        except ValueError:
            raise DeviceError("iDRAC connection validation failed") from None
        if not (policy.text(password) and isinstance(validate_certs, bool)):
            raise DeviceError("iDRAC connection validation failed")
        self._password = password
        self._validate_certs = validate_certs
        self._ca_path = ca_path

    def request(self, method, path, payload=None, statuses=(200,), missing_ok=False):
        path = policy.path(path)
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        try:
            with open_url(self.origin + path, data=data, method=method,
                          headers={"Accept": "application/json", "Content-Type": "application/json"},
                          url_username="automation", url_password=self._password,
                          force_basic_auth=True, validate_certs=self._validate_certs,
                          ca_path=self._ca_path, use_proxy=False, use_netrc=False,
                          follow_redirects="none", timeout=30) as response:
                status = response.getcode()
                policy.require(status in statuses)
                location = response.headers.get("Location")
                raw = response.read()
        except HTTPError as error:
            with error:
                if missing_ok and error.code == 404:
                    return None, None, 404
            raise DeviceError("iDRAC request failed") from None
        except policy.PolicyError:
            raise
        except (OSError, ValueError):
            raise DeviceError("iDRAC request failed") from None
        if not raw:
            return None, location, status
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            raise DeviceError("iDRAC response validation failed") from None
        policy.require(isinstance(body, dict))
        return body, location, status

    def get(self, path, statuses=(200,)):
        body, _, _ = self.request("GET", path, statuses=statuses)
        policy.require(isinstance(body, dict))
        return body

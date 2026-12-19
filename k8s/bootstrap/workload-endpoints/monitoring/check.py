import math
import re
import time
from urllib.request import urlopen

CERT_MANAGER = "http://cert-manager.cert-manager.svc:9402/metrics"
EXTERNAL_DNS = "http://pilot-external-dns-metrics.workload-gateway.svc:7979/metrics"
DAY = 86400
SAMPLE = re.compile(r"([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\S+)?")
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def scrape(url):
    with urlopen(url, timeout=8) as response:
        return response.read().decode().splitlines()


def metric(lines, metric_name, **labels):
    values = []
    for line in lines:
        if not line.startswith((metric_name + "{", metric_name + " ")):
            continue
        match = SAMPLE.fullmatch(line)
        if not match:
            raise ValueError(f"Invalid metric sample for {metric_name}")
        actual = dict(LABEL.findall(match[2] or ""))
        if all(actual.get(key) == value for key, value in labels.items()):
            values.append(float(match[3]))
    if len(values) != 1 or not math.isfinite(values[0]):
        raise ValueError(f"Expected one finite {metric_name} sample for {labels}, got {len(values)}")
    return values[0]


def check_certificates(lines, now):
    issues = []
    for name in ("pilot", "pilot-staging"):
        labels = {"name": name, "namespace": "workload-gateway"}
        try:
            expires = metric(lines, "certmanager_certificate_expiration_timestamp_seconds", **labels)
            days = (expires - now) / DAY
            print(f"{name}: {days:.1f} days until expiry")
            if days <= 7:
                issues.append(f"CRITICAL {name}: certificate expires within 7 days or has expired")
            elif days <= 21:
                issues.append(f"WARNING {name}: certificate expires within 21 days")
            ready = metric(lines, "certmanager_certificate_ready_status", condition="True", **labels)
            if ready != 1:
                issues.append(f"WARNING {name}: certificate is not Ready")
        except ValueError as error:
            issues.append(f"ERROR {name}: {error}")
    return issues


def check_external_dns(lines, now):
    last_sync = metric(lines, "external_dns_controller_last_sync_timestamp_seconds")
    errors = metric(lines, "external_dns_controller_consecutive_soft_errors")
    age = now - last_sync
    print(f"ExternalDNS: last successful reconciliation {age:.0f}s ago; {errors:g} consecutive soft errors")
    issues = []
    if last_sync <= 0 or age > 300:
        issues.append("CRITICAL ExternalDNS: no successful reconciliation in the past 5 minutes")
    if errors >= 3:
        issues.append("WARNING ExternalDNS: at least three consecutive reconciliation errors")
    return issues


def main():
    issues = []
    for name, url, check in (
        ("cert-manager", CERT_MANAGER, check_certificates),
        ("ExternalDNS", EXTERNAL_DNS, check_external_dns),
    ):
        try:
            lines = scrape(url)
            issues.extend(check(lines, time.time()))
        except (OSError, ValueError) as error:
            issues.append(f"ERROR {name}: {error}")
    for issue in issues:
        print(issue)
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())

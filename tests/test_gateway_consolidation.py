"""Verify shared Gateway/private-workloads consolidates all listeners with no partial manifests."""
from pathlib import Path
import json
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
GATEWAY_YAML = ROOT / "k8s/bootstrap/workload-endpoints/gateway.yaml"


def yq_docs(path: Path) -> list[dict]:
    res = subprocess.run(
        ["yq", "eval-all", "-o=json", "[.]", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return json.loads(res.stdout)


class GatewayConsolidationTests(unittest.TestCase):
    def test_no_partial_gateway_listener_manifests_or_per_listener_field_managers(self):
        partials = list((ROOT / "k8s").rglob("gateway-listener.yaml"))
        self.assertEqual(partials, [], f"unexpected partial gateway-listener manifests: {partials}")

        for path in (ROOT / "k8s").rglob("*"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            matches = re.findall(r"--field-manager=[a-z0-9-]+-https", text)
            self.assertEqual(
                matches,
                [],
                f"{path.relative_to(ROOT)} still references per-listener field managers: {matches}",
            )

    def test_gateway_declares_all_eight_listeners_in_one_resource(self):
        docs = yq_docs(GATEWAY_YAML)
        configs = [d for d in docs if d.get("kind") == "CiliumGatewayClassConfig"]
        self.assertEqual(len(configs), 1)
        self.assertEqual(
            configs[0]["spec"]["service"]["loadBalancerSourceRanges"],
            ["172.16.8.29/32", "172.16.0.68/32", "100.64.0.0/10"],
        )

        gateways = [d for d in docs if d.get("kind") == "Gateway"]
        self.assertEqual(len(gateways), 1)
        gw = gateways[0]
        self.assertEqual(gw["metadata"]["name"], "private-workloads")
        self.assertEqual(gw["metadata"]["namespace"], "workload-gateway")
        self.assertEqual(gw["spec"]["addresses"], [{"type": "IPAddress", "value": "172.16.80.17"}])

        listeners = {item["name"]: item for item in gw["spec"]["listeners"]}
        expected = {
            "pilot-http": ("HTTP", 80, "pilot.apps.jseba.dev", None, "workload-endpoint-pilot"),
            "pilot-https": ("HTTPS", 443, "pilot.apps.jseba.dev", "pilot-tls", "workload-endpoint-pilot"),
            "authentik-https": ("HTTPS", 443, "sso.jseba-auth.dev", "authentik-tls", "authentik"),
            "grafana-https": ("HTTPS", 443, "grafana.apps.jseba.dev", "grafana-tls", "monitoring"),
            "nautobot-https": ("HTTPS", 443, "nautobot.apps.jseba.dev", "nautobot-tls", "nautobot"),
            "forgejo-https": ("HTTPS", 443, "git.apps.jseba.dev", "forgejo-tls", "forgejo"),
            "woodpecker-https": ("HTTPS", 443, "ci.apps.jseba.dev", "woodpecker-tls", "woodpecker"),
            "zot-https": ("HTTPS", 443, "registry.apps.jseba.dev", "zot-tls", "zot"),
        }
        self.assertEqual(set(listeners.keys()), set(expected.keys()))

        for name, (proto, port, hostname, tls_secret, ns) in expected.items():
            item = listeners[name]
            self.assertEqual(item["protocol"], proto)
            self.assertEqual(item["port"], port)
            self.assertEqual(item["hostname"], hostname)
            self.assertEqual(
                item["allowedRoutes"]["namespaces"]["selector"]["matchLabels"],
                {"kubernetes.io/metadata.name": ns},
            )
            if tls_secret is None:
                self.assertNotIn("tls", item)
            else:
                self.assertEqual(item["tls"]["mode"], "Terminate")
                self.assertEqual(item["tls"]["certificateRefs"], [{"kind": "Secret", "name": tls_secret}])


if __name__ == "__main__":
    unittest.main()

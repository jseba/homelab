from http.client import HTTPSConnection
import socket
import ssl
import time


HOSTNAME = "sso.jseba-auth.dev"
GATEWAY = "cilium-gateway-private-workloads.workload-gateway.svc.cluster.local"
MIN_CERT_LIFETIME = 7 * 24 * 60 * 60


class GatewayConnection(HTTPSConnection):
    def connect(self):
        # Dial the internal Gateway Service, keeping the real SNI and HTTP Host.
        transport = socket.create_connection((GATEWAY, self.port), self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(transport, server_hostname=self.host)


def main():
    connection = GatewayConnection(HOSTNAME, timeout=10)
    try:
        connection.connect()
        expiry = ssl.cert_time_to_seconds(connection.sock.getpeercert()["notAfter"])
        remaining = expiry - time.time()
        if remaining < MIN_CERT_LIFETIME:
            raise ValueError(f"served certificate expires in {remaining / 86400:.1f} days")
        connection.request("GET", "/-/health/ready/", headers={"Connection": "close"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"readiness returned HTTP {response.status}")
        print(f"{HOSTNAME} is ready over trusted HTTPS, certificate valid for {remaining / 86400:.1f} more days")
    finally:
        connection.close()


if __name__ == "__main__":
    main()

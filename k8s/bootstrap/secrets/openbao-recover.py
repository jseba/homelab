#!/usr/bin/env python3
"""Recover an ephemeral root token using the independent userpass identity."""

import base64
import getpass
import json
import os
import signal
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

PRODUCTION_ADDR = "https://127.0.0.1:18200"
RESTORE_ADDR = "https://127.0.0.1:18201"
CA_FILE = "k8s/bootstrap/secrets/openbao-ca.pem"
ATTEMPT = "sys/generate-root-token/attempt"
POLICY = "openbao-root-recovery"


class Failure(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Failure("server redirect refused; check the active-service forward")


def main():
    args = sys.argv[1:]
    restore = len(args) == 2 and args[0] == "--restore"
    if restore:
        args = args[1:]
    if len(args) != 1 or args[0].startswith("-"):
        raise Failure("usage: python3 omni/secrets/openbao-recover.py [--restore] ENCRYPTED_INIT_JSON")
    addr = RESTORE_ADDR if restore else PRODUCTION_ADDR
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise Failure("an interactive terminal is required")
    print(f"Recovery target: {'RESTORE' if restore else 'PRODUCTION'} {addr}", flush=True)
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)


    context = ssl.create_default_context(cafile=CA_FILE)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect()
    )

    def api(method, path, token=None, data=None, expect_denied=False):
        headers = {"Accept": "application/json"}
        if token:
            headers["X-Vault-Token"] = token
        body = None
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(addr + "/v1/" + path, data=body,
                                         headers=headers, method=method)
        try:
            with opener.open(request, timeout=15) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if expect_denied and error.code == 403:
                return None
            raise Failure("OpenBao API request failed") from None
        except (OSError, urllib.error.URLError):
            raise Failure("OpenBao connection or TLS verification failed") from None
        if expect_denied:
            raise Failure("revoked root token was not denied")
        return json.loads(raw) if raw else {}

    # SOPS inherits its normal age configuration. Neither plaintext nor errors
    # are written to disk or the terminal by this process.
    decrypted = subprocess.run(["sops", "decrypt", "--", args[0]],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, check=True)
    init = json.loads(decrypted.stdout)
    share = init["recovery_keys_b64"][0]
    del init, decrypted
    if not isinstance(share, str) or not share:
        raise Failure("backup has no recovery share")

    recovery_token = None
    root_token = None
    login_requested = False
    login_received = False
    attempt_requested = False
    submission_started = False
    submission_complete = False
    root_revoked = False
    login_revoked = False
    blocked = {signal.SIGINT, signal.SIGTERM}
    try:
        password = getpass.getpass("Recovery account password: ")
        if not password:
            raise Failure("empty password")
        # Keep a successfully returned token inside the cleanup scope before
        # allowing a terminal interrupt to be delivered.
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
        try:
            login_requested = True
            login = api("POST", "auth/recovery-userpass/login/break-glass",
                        data={"password": password})
            recovery_token = login["auth"]["client_token"]
            login_received = True
            del login, password
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        if not isinstance(recovery_token, str) or not recovery_token:
            raise Failure("invalid recovery login response")
        identity = api("GET", "auth/token/lookup-self", recovery_token)["data"]
        if (set(identity.get("policies", [])) != {POLICY}
                or identity.get("type") != "service"
                or identity.get("explicit_max_ttl") != 900
                or not 0 < identity.get("ttl", 0) <= 900):
            raise Failure("recovery token policy or lifetime mismatch")
        progress = api("GET", ATTEMPT, recovery_token)["data"]
        if progress.get("started") is not False:
            raise Failure("generation attempt already active or state unclear; do not cancel it")
        attempt_requested = True
        attempt = api("POST", ATTEMPT, recovery_token, {})["data"]
        nonce, otp = attempt.get("nonce"), attempt.get("otp")
        if (not isinstance(nonce, str) or not nonce or not isinstance(otp, str)
                or not otp.isascii() or not otp.isalnum() or attempt.get("required") != 1):
            raise Failure("invalid generation attempt or recovery threshold")

        previous = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
        try:
            submission_started = True
            result = api("POST", "sys/generate-root-token/update", recovery_token,
                         {"key": share, "nonce": nonce})["data"]
            if result.get("complete") is not True or result.get("nonce") != nonce:
                raise Failure("root generation did not complete")
            encoded = result["encoded_token"]
            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
            otp_bytes = otp.encode("ascii")
            if len(decoded) != len(otp_bytes):
                raise Failure("encoded token length mismatch")
            root_token = bytes(a ^ b for a, b in zip(decoded, otp_bytes)).decode("ascii")
            if not root_token:
                raise Failure("empty generated token")
            submission_complete = True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        root = api("GET", "auth/token/lookup-self", root_token)["data"]
        if set(root.get("policies", [])) != {"root"}:
            raise Failure("generated token is not root")

        print("Root verified. Run only approved commands in the dedicated shell; exit when finished.", flush=True)
        shell_env = os.environ.copy()
        shell_env.pop("VAULT_TOKEN", None)
        shell_env.pop("BASH_ENV", None)
        shell_env.pop("ENV", None)
        shell_env.update(BAO_TOKEN=root_token, BAO_ADDR=addr,
                         BAO_CACERT=os.path.abspath(CA_FILE), HISTFILE="/dev/null")
        subprocess.run(["bash", "--noprofile", "--norc"], env=shell_env, check=True)
    finally:
        # Do not let repeated terminal interrupts interrupt token cleanup.
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
        try:
            if root_token:
                try:
                    api("POST", "auth/token/revoke-self", root_token, {})
                    api("GET", "auth/token/lookup-self", root_token, expect_denied=True)
                    root_revoked = True
                    print("Generated root revoked; lookup returned HTTP 403.")
                except BaseException:
                    print("FAIL: root revocation or HTTP 403 verification is unconfirmed; treat the root as live.", file=sys.stderr)
            if submission_started and not submission_complete:
                print("FAIL: root generation result is uncertain; an orphan root token may exist.", file=sys.stderr)
            elif attempt_requested and not submission_started:
                print("FAIL: a generation attempt may remain; inspect ownership before any cancellation.", file=sys.stderr)
            if login_requested and not login_received:
                print("FAIL: recovery login result is uncertain; a short-lived login token may exist.", file=sys.stderr)
            if recovery_token:
                try:
                    api("POST", "auth/token/revoke-self", recovery_token, {})
                    login_revoked = True
                except BaseException:
                    print("FAIL: recovery login revocation unconfirmed; its maximum lifetime is 15 minutes.", file=sys.stderr)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    if not root_revoked or not login_revoked:
        raise Failure("token cleanup unconfirmed")
    print("Recovery login revoked.")


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        if isinstance(error, Failure):
            print("FAIL: " + str(error), file=sys.stderr)
        print("Recovery failed or was interrupted. Retain recovery credentials and investigate; "
              "do not restart or reinitialize OpenBao.", file=sys.stderr)
        sys.exit(1)

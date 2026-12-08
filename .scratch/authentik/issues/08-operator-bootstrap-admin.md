# Bootstrap Authentik admin access and recovery

Status: resolved
Type: task
Linear: [LAB-12](https://linear.app/sebalabs/issue/LAB-12/bootstrap-authentik-admin-access-and-recovery)
Blocked by: 07

Owner is the identity service operator. Use the [private loopback forward](../../../omni/authentik/README.md#operator-setup-and-recovery) from existing Omni-authenticated Kubernetes access. Open `http://127.0.0.1:9000/setup`, which starts the setup session and redirects to the initial setup flow. Set the local admin credentials and replace the prefilled loopback Base URL with `https://sso.jseba-auth.dev`. Keep admin credentials and recovery information in the approved private store.

- Enroll MFA for normal administrator access and verify a fresh login. Verify the separate break-glass access procedure, including authenticated access to the worker and the documented time-limited recovery flow. Use Omni as the independent cluster access path and keep application login configuration out of the Omni recovery path.
- Handoff: confirm setup completed, the canonical HTTPS URL was persisted, a fresh administrator login was tested, and break-glass access and custodianship were verified. Record outcomes and runbook references only. This confirmation permits route activation.

[First steps](https://docs.goauthentik.io/install-config/first-steps/) · [Login recovery](https://docs.goauthentik.io/troubleshooting/login/)

## Progress

- The operator completed setup and accessed the admin dashboard as `akadmin`. Live checks confirmed setup completion, an active administrator with a configured password, and both Authentik Deployments Ready.
- The stored Base URL was `https://sso.jseba.dev`. Corrected the saved system setting to `https://sso.jseba-auth.dev` and read it back from the database.
- The operator confirmed a fresh `josh_admin` login with MFA, access to the Admin interface, and storage of recovery credentials in the private store. Authentik recorded a TOTP validation followed by a successful login at `21:33:55Z` on December 8, 2026.
- An Omni-authenticated worker generated a five-minute recovery link. On a separate loopback forward it authenticated the test session as `akadmin`, and the app rejected reuse. Revoked that session and confirmed the recovery token was gone.

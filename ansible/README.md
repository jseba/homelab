# Kosmos FreeBSD Router — Operations and Isolated Rebuild

Ansible manages the native FreeBSD 15.1 production router. Phase 1 is
complete: the operator reports more than 72 hours as the primary router
with no noticeable client differences, following a no-cable-change
evaluation beside OPNsense on the existing infrastructure. OPNsense is
out of service. The router has **not** moved to the new Proxmox cluster.

Routine convergence uses the production inventory directly. Isolated
rebuild instructions and historical lab evidence are separate below.
Omada service/data/device migration awaits the next maintenance window;
this cleanup does not restore data, adopt devices, or shut down the old
controller. [CUTOVER.md](CUTOVER.md) retains the later-phase gates.
Documentation does not authorize their execution.

## Dell iDRAC

[IDRAC.md](IDRAC.md) covers the Ansible/OpenManage account, persistent settings,
one-time boot/power, and separately authorized RAID0 storage workflows. Use the
explicit `idrac-inventory.yml`; these operations are separate from the router
runbook below. Ordinary enrollment/settings/boot runs never create arrays.

## Arista switch management and bootstrap

`switch-inventory.yml` is separate from the router inventory. Its
`arista_switches` are `arista-7010t` (`172.16.255.2`) and `arista-7050s`
(`172.16.255.1`). Normal access uses `automation`, `network_cli` with
`ansible-pylibssh`, and the controller key
`~/.ssh/kosmos-arista-automation`. Keep the console-verified host keys in
`~/.ssh/known_hosts`; if a pin is missing or changes, verify it at the
console before updating it. Do not bypass host-key checking.

For adoption, the following preparation does not authorize contacting or
modifying a switch. Install the pinned collections beside the playbook with
`just ansible-galaxy collection install -r requirements.yml -p collections`.
If the dedicated key does not already exist, create it on the controller
without overwriting an existing private or public key:

```sh
umask 077
ssh-keygen -t ecdsa -b 521 -N '' -C kosmos-arista-automation -f ~/.ssh/kosmos-arista-automation
```

The file-based connection requires a noninteractive key. Protect the private
key with controller file permissions and keep it out of the repository.
The existing `admin` password is encrypted as `arista_admin_password` in
`ansible/secrets/arista-recovery.sops.yaml`; it is decrypted explicitly
only for bootstrap. Keep `admin` unchanged and recovery-only. Never put
the password in extra-vars or print inventory variable values.

### Routine baseline

From the repository root, run the read-only management entrypoint:

```sh
just ansible-playbook -i switch-inventory.yml switch.yml
```

Optionally add `--limit <inventory_hostname>` to select a switch. The
`switch_baseline` role proves a fresh key login with the pinned host key,
uses EOS `enable` to verify privilege 15, and checks the configured automation
role and key, switch-local recovery admin and AAA, and a clean running-to-startup
configuration diff. A normal run enters and exits configuration mode without
edits to check authorization; check mode skips that probe but still reads the
live switch.

The baseline never decrypts the recovery password, updates or saves
configuration, or falls back to `admin`. It does not prove a new recovery
password or serial login. Add future management roles after the baseline in
`switch.yml`. The explicitly scoped bootstrap and recovery rotation entrypoints
remain separate and reuse the relevant baseline checks.

### Storage VLAN on workers

The opt-in `switch_vlans` role uses `switch_storage_vlan` from
`switch-inventory.yml`. VLAN 240 (`DRBD_STORAGE`) on `arista-7050s`
carries DRBD over TCP for six storage nodes: Ethernet21
(`talos-yl7-iyo`), Ethernet23 (`talos-h5q-d7w`), Ethernet25
(`talos-x9q-80x`), Ethernet22 (`talos-87f-5l9`), Ethernet24
(`talos-ckb-axc`), and Ethernet27 (`talos-nr3-a2u`). The `talos-rkz-x08`
control plane stays off VLAN 240. The trunks retain untagged native VLAN 1
and accept only VLANs 1 and 240. An EOS trunk group confines VLAN 240 to
those ports, excluding inter-switch trunks even if they allow all VLANs.
The role does not change the 7010T or add an SVI.

Install the pinned collections beside the playbook so they take precedence
over user-wide versions. Older `ansible.netcommon` imports
`remove_internal_keys`, which is absent in ansible-core 2.21; older
`arista.eos` does not support the configuration fragment used by this role.
From the repository root:

```sh
devenv shell -- just ansible-galaxy collection install -r requirements.yml -p collections
```

Preview the storage VLAN configuration:

```sh
devenv shell -- just ansible-playbook -i switch-inventory.yml switch.yml \
  --limit arista-7050s --tags switch_vlans --check --diff
```

The baseline runs first. The dry run aborts its EOS configuration session
without committing or saving. Expect no diff on a converged switch. An
unexpected VLAN name or conflicting configuration fails the ownership check.
Apply reviewed changes only after separate approval, with console access, the
verified port map, and no other configuration writer. Apply verifies storage
and native VLAN membership before saving. A failed post-check leaves the
change unsaved; inspect running state before any retry.

### Bootstrap

Prior `admin` SSH access does not establish that key-based access works
on either installed EOS version. Qualify each switch independently. In a
separately authorized maintenance window, establish console recovery and a
verified current configuration backup first. Work on exactly one switch
at a time, with a single configuration writer. From the repository root,
set `host` to one of the inventory names above and preview:

```sh
just ansible-playbook -i switch-inventory.yml switch-bootstrap.yml --limit "$host" -e '{"arista_bootstrap":true}' --check
```

Check mode reads the live account using `admin` and EOS `enable`. It makes
no configuration change and does not prove key login. Review the preview before
running the same command without `--check`. Apply creates `automation` only
if absent, with the `network-admin` role, privilege 15, the controller public
key, and an unretained generated password. It does not rewrite an existing
account. Apply proves fresh key-based SSH before using EOS `enable` to verify
that `automation` can reach privilege 15 and read its exact running role and
key. It does not require privilege 15 at login or save configuration.

After a successful apply, verify configuration authorization through the
verified automation session: use `enable`, then enter configuration mode and exit without
editing anything. Review running versus startup configuration without
printing password hashes. Stop if the difference contains anything beyond
the intended automation-user change; coordinate with the single writer and
resolve unrelated changes before proceeding. Only then, with explicit
authorization, run `copy running-config startup-config`.

After saving, prove a fresh automation `network_cli` session again. Use `enable`
to confirm effective privilege 15 and check that the expected public key is
present in startup configuration, without displaying secret hashes. On failure,
stop and use console recovery. If rollback is needed, remove only the
automation user created by this bootstrap; do not rotate `admin` or replace
the whole configuration.

### Rotate the local recovery credential

Rotate one switch at a time, starting with `arista-7010t`, in a separately
authorized maintenance window with a single configuration writer. Before
starting, verify the existing `admin` password over the physical serial
console, including entry to configuration mode, and verify that startup
configuration is a working, clean baseline. Keep the original credential
and startup configuration available for rollback. The bootstrap-only
`arista_admin_password` in `ansible/secrets/arista-recovery.sops.yaml`
remains necessary for an untouched switch; it is not the desired rotation
credential.

Each switch's desired password is `arista_recovery_password` in
`ansible/secrets/<inventory_hostname>-recovery.sops.yaml`. For another switch,
use the existing SOPS recipients and `just sops edit` to prepare its per-host
file with that key and a unique, cryptographically random 48-character
lowercase hexadecimal value. Generate and enter it securely without printing
it to terminal output, shell history, or logs. Retrieve it interactively with
`just sops edit`, or from an appropriately protected offline store; do not put
it in extra-vars or logs.

From the repository root, set `host` to exactly one inventory hostname and
preview, then run the same command without `--check` only when authorized:

```sh
just ansible-playbook -i switch-inventory.yml switch-rotate-recovery.yml --limit "$host" -e '{"arista_rotate_recovery":true}' --check
```

The guard requires fresh key-based `automation` access, a local
`network-admin` admin account with a SHA-512 secret, switch-local serial
login, enable authentication, and exec authorization, no configured command
authorization, and a clean saved baseline. Older EOS may omit the disabled
serial command authorization default. Check mode makes no changes. Apply changes only
the local `admin` secret when needed, independently verifies a fresh password
SSH session with privilege and configuration-read access, and does not save
startup configuration. It does not change AAA or other accounts. SSH proof
does not replace the serial gate.

Before saving or proceeding to another switch, use the replacement password
for a fresh physical serial login and verify entry to configuration mode.
If either proof fails, stop; use the separately verified key-based
`automation` access to restore the original `admin` secret without saving,
and use console recovery if necessary. Keep the original credential and
startup baseline until recovery is confirmed. After successful serial proof,
inspect the running-versus-startup diff without displaying password hashes;
stop on unrelated changes. Only with separate explicit authorization save
with `copy running-config startup-config`.

## Scope

The new router replaces the OPNsense services:

- Firewall and IPv4 NAT
- DHCPv4, served by dnsmasq
- AdGuard Home, the primary DNS and ad filter
- Unbound, the recursive DNS resolver
- Tailscale

The production management endpoint is `172.16.0.1`, without a Proxmox
jump host (`router_direct_addr=172.16.0.1`, `router_via_jump=false`).
An isolated rebuild deliberately starts as `router-staging` at
`192.168.0.1/24`. Never apply staging overrides to the production router.

The migration uses a fresh DHCP lease database and removes downstream
DHCPv6 prefix delegation. The LDAP host address changes from `172.16.48.5`
to `172.16.48.6` to fix a collision with `access`.

## Architecture

### Kosmos workload Gateway address reservation

Reserve `172.16.80.17` through `172.16.80.24` on the existing
`172.16.0.0/16` LAN for Kosmos workload load balancers. The shared LAN
Gateway uses `172.16.80.17`. Hold the other seven addresses for growth.
Keep this range out of DHCP and other static assignments. The LAN mask
remains `/16`.

The range was checked against the live DHCP scope and lease file, the
repository inventory, and Kubernetes node, Pod and Service addresses on
2026-12-05. The LAN router received no ARP responses for the eight
addresses. Repeat the conflict check immediately before announcing the
Gateway VIP.

### Router placement

Inventory identifies VM 4000 on Proxmox host `pve1` (`172.16.228.2`).
The recorded VM sizing is 4 CPUs, 12 GiB of RAM, and 60 GiB of storage
from `local-zfs`. This is not evidence of new-cluster placement or a
physical bridge/port mapping; discover those before hypervisor work.

The router uses `vtnet0` for WAN and `vtnet1` for LAN, with `vtnet1`
carried by `bridge0`. The isolated rebuild overrides use a Proxmox jump
path and a runtime-only `192.168.0.254/24` alias on `vmbr2`. Confirm that
bridge's isolation before opting in. Production defaults do not manage
that alias (`bootstrap_manage_vmbr2=false`).

The historical staging jump host used `172.16.254.1`. That lab address
is retained as historical context, not the current inventory endpoint.

Historical isolated staging service addresses (not production endpoints):

| Service | IPv4 | IPv6 |
|---|---|---|
| dnsmasq | `192.168.0.67` | `fd26:a8:4000::67` |
| unbound | `192.168.0.54` | `fd26:a8:4000::54` |
| adguard | `192.168.0.53` | `fd26:a8:4000::53` |
| tailscale | `192.168.0.68` | `fd26:a8:4000::68` |
| omada | `192.168.0.69` | `fd26:a8:4000::69` |
| kanidm | `192.168.0.70` | `fd26:a8:4000::70` |

The isolated staging LAN address is `192.168.0.1/24`, IPv6
`fd26:a8:4000::1/64`. Production topology defaults (WAN and LAN interfaces,
addresses, pools, and jail addresses) live in `group_vars/routers.yml`.
Network policy, system settings, and service application defaults live in
their owning role defaults; migrated service data (static reservations, DNS
overrides, the AdGuard source path, Tailscale state) remains in
`host_vars/router.yml`.

Production adds a dnsmasq DHCPv6 alias at `fd26:a8:6010:1:1::67/64`. The
alias sits on the pool's `/64` but outside the served `/80` pool. The role
adds this alias in production mode only. The stage needs no alias.

## Source Credentials and Approved Changes

The source configuration files stay local:

- `migrate/config-router.int.jseba.dev-20261106093429.xml`
- `migrate/config-AdGuardHome-20261106.yaml`

The source export files contain credentials: the source root bcrypt hash,
the old Tailscale auth key, and the AdGuard hash. `.gitignore` excludes
the export files, and these credentials stay excluded. The source root
hash is not migrated. The old XML auth key is never used automatically.
The runtime auth key comes from `router_services_tailscale_auth_key` in `host_vars/router.sops.yaml` or an interactive login.

The migration reproduces the source state with these approved changes:

- 29 static DHCP reservations migrate, in both modes
- 7 enabled DNS overrides migrate; the 2 disabled records stay disabled
- Staging registers MAC and hostname only for the static map, no production
  IPs on the stage LAN
- LDAP IP fix to `172.16.48.6`, described above
- Fresh DHCP lease database on the stage
- No downstream DHCPv6 prefix delegation

The full static-map table lives in `host_vars/router.yml`. This runbook does
not duplicate the 29 IP entries. The stage overrides in `staging.yml` take
precedence over both locations.

## Controller, Bootstrap, and SSH

Enter the existing devenv environment and run commands from the repository root:

```
cd /home/josh/Sources/kosmos
```

The recorded Linux controller repo root is `/home/josh/Sources/kosmos`.
The SSH inventory host is `router` under `routers`, connecting directly
to production `172.16.0.1`. The Python interpreter is `/usr/local/bin/python3.11`.

Before you deploy, the controller key pair must exist. The private key is at
`/home/josh/.ssh/ansible@ops.jseba.dev`, and the matching `.pub` file must
sit beside it. The collection install does not create this key.

### Isolated rebuild only

Do not run the seed/bootstrap path for routine convergence or after a
hypervisor reboot. It deliberately retains the safe isolated
`router-staging` hostname and `192.168.0.1/24` firstboot network; never
rearm it on the production router.

The image uses FreeBSD native `nuageinit` (NoCloud v2), not Python
cloud-init. On an isolated rebuild target only, a first-boot console
rearm is required when `nuageinit` was disabled or the guest lacks sudo:

```
mount -u /
zfs mount -a
sysrc nuageinit_enable=YES
touch /firstboot
sync
```

The bootstrap playbook never powers the VM. It stages the snippets,
sets the host CPU, and refreshes the existing Proxmox-managed cloud-init
drive. It does not start, stop, or reboot the VM.

Install the collections before deployment:

```
just ansible-galaxy collection install -r requirements.yml
```

For an isolated rebuild whose VM/bridge identities and isolation have
been verified, opt in explicitly:

```
just ansible-playbook bootstrap.yml -e @staging.yml
```

`staging.yml` sets `router_via_jump=true` and
`bootstrap_manage_vmbr2=true`. A lost staging runtime alias after a
hypervisor reboot needs a separately scoped alias repair or console
access, not a seed refresh.

If the NIC queue values need a change, stop VM 4000 before you run the
playbook. The value of `router_virtio_queues` must be a whole number
from 1 up to the total core count (cores times sockets) in the live VM
config. A seed run that must stage on a running VM can set
`bootstrap_set_virtio_queues=false`. The bootstrap never powers the VM.

For an approved isolated rebuild, a full VM stop and start is manual
after seeding, so the `host` CPU (nested VMX) applies. Then run
`just ansible-playbook router.yml -e @staging.yml` against that isolated
target only. Ansible removes obsolete
`/etc/rc.conf.d/{network,hostname,routing}` files, disables `nuageinit`
and `rtsold`, and manages the network centrally. `dhcpcd` is the only
WAN IPv6 client; the base SYNCDHCP handles WAN IPv4.

For an isolated-target reachability check, pass the same overrides:

```
just ansible router -e @staging.yml -m ansible.builtin.ping
```

### Encrypted host variables

Connect the already-configured operator YubiKey. On Linux, the controller
needs a working PC/SC service. The plugin can request the device PIN and
touch. Do not provision or regenerate a YubiKey identity.

Create or edit the encrypted host variables:

```
just sops edit host_vars/router.sops.yaml
```

Enter these variables in the SOPS editor:

- `router_services_tailscale_auth_key`
- `router_services_kanidm_acme_email`
- `router_services_kanidm_cloudflare_api_token`

You can omit the Tailscale key to use interactive authorization. ACME
requires supplied values or existing nonempty host files. Ansible loads
the encrypted host variables automatically. Do not add an extra
`-e @...` argument for this file.

Commit only the encrypted file, with `ENC[...]` values and SOPS metadata.
Never put private identities, plaintext credentials, or shell-history
secrets in the repository.

Keep the recovery identity offline and outside the repository. For recovery,
use an explicit external key-command override:

```
SOPS_AGE_KEY_CMD='cat /absolute/external/path/recovery-identity.txt' just ansible-playbook router.yml
```

Do not change recipients for recovery or copy the identity into the repository.
After an intentional recipient change, update the encrypted file and review
the encrypted diff:

```
just sops updatekeys host_vars/router.sops.yaml
```

Creation rules do not retroactively update existing files.

`just ansible-inventory --host router` and `just ansible-inventory --list`
can print decrypted values. Use them only with nonsecret verification
fixtures. Secret task logging protections remain necessary.

## Production Operations

Use the direct production inventory without staging overrides or a
cutover-confirmation flag:

```
just ansible-playbook router.yml
```

A full run converges the deployed router and can install packages over
HTTPS from the external package catalog. It does not migrate Omada data
or devices. For targeted tuning, use the "Network Performance Tuning"
section. OS, interface, and isolated staging-LAN validations still apply.

The full order is `freebsd_system`, then `router_network`, then
bhyve/Bastille and the service roles. `router_network` changes connectivity:
network migrations require independent console access, preinstalled
dependencies/jail releases, and working upstream/resolver access for
later network-dependent tasks. Detached activation does not make
arbitrary partial/tagged runs safe. Service-only tags assume system,
network, and jail prerequisites already converged.

Make sure that the router answers before you deploy:

```
just ansible router -m ansible.builtin.ping
```

The services run inside Bastille. List the jails:

```
just ansible router -b -m ansible.builtin.command -a 'bastille list'
```

## Nested KVM Tunable

The historical isolated guest ran vm-bhyve. The first nested boot paused with a QEMU KVM
emulation error (`VMLAUNCH` failure `0f01c2`). The upstream cause is
tracked at
<https://gitlab.com/qemu-project/qemu/-/work_items/337>.

The VM `cpu` mode is `host` for nested VMX. `/boot/loader.conf` must set
`hw.vmm.vmx.use_apic_vid="0"`, which the playbook manages.

A reboot is required after this tunable change. The playbook applies it, but
the value loads only at boot.

Historical isolated nested VM boot was verified. After a clean guest reboot, the value of
`sysctl hw.vmm.vmx.cap.virtual_interrupt_delivery` is `0`. A native
vm-bhyve CREATE and START of a new 256 MiB, 1 CPU UEFI guest succeeded. The
serial console shows the BHYVE 256 MB firmware boot manager (DeviceManager,
BootManager, Continue, Reset). The outer Proxmox VM stayed running during
this test. This is real nested guest execution. The test used no guest OS
workload. The temporary probe VM is removed. It is not a persistent
workload.

Historical isolated boot persistence was verified after the reboot: the
4 service jails autostarted, and `bridge0` alone owned LAN IPv4
`192.168.0.1`. `vtnet1` had no IP address. The higher-precedence cloud
network fragments were removed. These are lab observations, not current
production acceptance evidence.

The vm-bhyve ZFS dataset is `zroot/vm` (mounted at `/var/vm`); the Bastille
dataset is `zroot/bastille`.

## Network Performance Tuning

This section records historical isolated tuning and its measured lab
scope, not production proof. The targets are a 1 Gbps symmetric WAN,
a 10/25 Gbps server LAN, and ordinary clients.

| Setting | What it does | Why |
|---|---|---|
| `net.isr.maxthreads=-1` (boot only, `/boot/loader.conf`) | One netisr worker per CPU, 4 workers on this VM | Allows deferred protocol work to use all four vCPUs instead of one. Direct RX processing stays unchanged |
| `net.isr.bindthreads=1` (boot only, `/boot/loader.conf`) | Binds each worker to one CPU | Limits worker migration and cache churn. It does not reserve CPU cores |
| `queues=4` on `--net0` and `--net1` (Proxmox VM config, changed only while the VM is stopped) | Four VirtIO TX/RX queue pairs per NIC | Matches the four vCPUs so independent flows can use multiple receive paths. No guest `hw.vtnet.mq_max_pairs` override is needed. Other NIC properties stay unchanged |
| `net.link.bridge.pfil_bridge=1` (existing) | Filter on the bridge, not on each member | Avoids a duplicate member+bridge inspection per bridged hop. Routed packets and jail hops can still cross PF more than once |
| `net.link.bridge.pfil_member=0` (existing) | PF skips the member interfaces | No double filter pass on a bridged hop |
| `net.link.bridge.pfil_local_phys=0` (existing) | Host-bound packets skip a second physical pass | PF sees host traffic only on the bridge |
| `net.link.bridge.pfil_onlyip=0` (existing) | Non-IP EtherTypes pass without an IP filter pass | Transit of non-IP EtherTypes stays permitted |
| `net.inet.ip.forwarding=1` and `net.inet6.ip6.forwarding=1` (host, and jails through `jexec` plus jail `sysctl.conf`, existing) | Enables routing | Routing requirement, no speed claim |
| NIC offloads disabled (managed) | Guest offloads stay off | Prior bridge-compat policy. Hardware LRO is off by default and interacts badly with IP forwarding |
| TCP 8 MiB ceilings, autotuning, cubic, queue limits 256, mbuf counts, `dispatch=direct` (stock) | Endpoint and transport defaults, unchanged | Endpoint TCP does not limit transit forwarding |

The two `net.isr` keys shape the worker path only. The FreeBSD source
sets the default dispatch policy to `direct`. A directly dispatched
packet runs inline on the CPU that receives it. The worker count and
binding do not limit which CPUs handle direct RX. Keep `dispatch`
unset until a benchmark justifies a change.

Both `net.isr` keys are read once at boot (`RDTUN`). A runtime `sysctl`
write fails.

### MTU and jumbo frames

Client and WAN MTU stay 1500. Jumbo frames are a server-VLAN option
only. A 9000-byte path needs every hop at 9000: the switch ports and
VLAN, the Proxmox bridge, the guest NIC, `bridge0`, and the jail
`epair` links. In Proxmox, the VirtIO NIC must also advertise the MTU
with `mtu=9000` on the NIC line. Without it, the guest cannot set an
MTU above 1500, even with a 9000-byte bridge. PMTUD must work across
MTU boundaries. ICMPv4 type 3
code 4 (fragmentation needed) and ICMPv6 type 2 (packet too big) must
reach the sender.

A jumbo VLAN must not share an IP subnet with 1500-byte clients.
Direct Layer 2 traffic has no router to report the MTU mismatch.

The PF template already admits ICMPv6 type 2 on WAN. The current rules
are expected to pass ICMPv4 fragmentation-needed on established flows.
No firewall or switch change is part of this tuning. The Arista switch
can route between trusted server VLANs that share one policy. Traffic
that crosses a policy boundary keeps its path through PF. Jumbo tests
belong in an isolated lab.

### Limits

The stage is a virtual guest on one host. The lab cannot certify a
25 Gbps physical NIC line rate or 1 Gbps ISP behavior.

### Measured lab benchmark

All four profiles ran on the real transit path in this lab. Two Debian 13
cloud-image endpoints (Proxmox VMs 4111 and 4112, 2 vCPUs each) ran
iperf 3.21 across the router. The endpoints sit on the isolated
hypervisor bridges `vmbr2` and `vmbr4`. The client `192.168.0.50` reaches
the server `10.99.99.10` through the router addresses `192.168.0.1` and
`10.99.99.1`. The path is real routed transit: client pings return with
`ttl=63` after one router hop, and a probe with TTL 1 expires at
`192.168.0.1`. PF match counters increase on the transit path. No
production WAN link carried this load.

Each TCP number is the median of three 6-second runs after a 1-second
warm-up. The latency sample sends 120 pings during one 950 Mbps TCP load,
and all 120 pings return in every profile. The achieved load is
0.9497–0.9500 Gbps. The router VM has 4 vCPUs and 12 GiB of RAM on a
shared Proxmox host with an Atom C3758R CPU. Path MTU is 1500 and router
NIC offloads stay disabled. The stack stays stock: 8 MiB TCP buffers,
cubic, and a 256 protocol queue limit.

Forward is client to server. Values are median Gbps, with the min–max
range in parentheses. Loaded RTT p95 is in ms. Profile B adds four bound
netisr workers. Profile C adds four NIC queue pairs. Profile D combines
both.

| Profile | TCP 1-flow forward | TCP 1-flow reverse | TCP 4-flow forward | TCP 4-flow reverse | Loaded RTT p95 |
|---|---|---|---|---|---|
| A stock | 1.222 (1.164–1.281) | 1.937 (1.933–1.988) | 1.147 (1.099–1.156) | 1.992 (1.892–2.016) | 2.78 |
| B workers only | 1.449 (1.294–1.516) | 1.978 (1.967–2.004) | 1.423 (1.355–1.463) | 1.975 (1.966–1.992) | 1.77 |
| C multiqueue only | 1.249 (1.242–1.330) | 1.805 (1.796–1.836) | 2.621 (2.573–2.626) | 2.511 (2.272–2.596) | 1.61 |
| D combined | 1.461 (1.391–1.480) | 1.833 (1.820–1.845) | 2.681 (2.606–2.898) | 2.518 (2.517–2.583) | 1.52 |

Interpretation:

- Direct dispatch runs receive work inline in every profile. The phase B
  gain cannot be tied to the extra workers alone. One reboot separates
  the phases, so IRQ placement and cache state also move.
- Multiqueue is the one change that clearly helps 4-flow TCP. It costs
  about 5–7% on single-flow reverse, which stays above the 1 Gbps WAN
  target.
- Profile D keeps the multiqueue gain and has the lowest observed
  loaded p95. D is the selected stage profile. The router reports
  `maxthreads 4`, `numthreads 4`, `bindthreads 1`, `dispatch direct`,
  and `act_vq_pairs 4` on the benchmark NICs.

The UDP cases do not measure small-packet router capacity. The requested
loads were 660 Mbps with 128-byte datagrams and 950 Mbps with 1400-byte
datagrams. The 2-vCPU endpoint sender ran near 100% CPU and did not hold
the 128-byte offered rate. On the endpoints, `UdpRcvbufErrors` equals
`UdpInErrors`, which points at the endpoint receive buffers. Router NIC
error and drop deltas were 0, and the netisr software queue drops stayed
0. Do not read this as a loss-free 1 Gbps small-packet result.

NAT, jumbo frames, and PMTUD now have measured evidence in the section
that follows. The measured path is an isolated two-bridge
lab transit with no production WAN traffic. The multiqueue gain fits the
planned 10/25 Gbps server LAN case, east-west inside one trusted policy
on the Arista switch. The lab still cannot certify a physical 10/25
Gbps line rate.

### Verified NAT, jumbo, and PMTUD evidence

These checks ran after the combined profile D apply, on isolated test
interfaces. The NAT WAN address is a simulated address on a test
interface. This is not a physical WAN claim.

The IPv4 NAT values are medians of three runs per direction. IPv6 uses
one smoke run per direction.

| Flow | Forward Gbps | Reverse Gbps | Translated peer |
|---|---|---|---|
| IPv4 NAT, 4 TCP flows | 2.602 (2.541–2.794) | 2.163 (2.030–2.391) | `10.99.99.1` (receiver `--get-server-output`) |
| IPv6 NAT, one 4-flow smoke | 1.951 | 2.073 | `fd99:99::1` |

- Jumbo pings crossed the router hop, 3 of 3 received with `ttl=63`:
  IPv4 DF payload 8972 bytes and IPv6 payload 8952 bytes.
- The jumbo topology is a separate hairpin with two IP subnets on
  `vmbr4`/`vtnet2`. It is not comparable to the earlier MTU 1500
  series. This is a one-off on a different topology, not a causal
  jumbo improvement claim.
- At a real 9000-to-1500 boundary, an oversized ping returns IPv4
  `Frag needed and DF set (mtu = 1500)` and IPv6 `Packet too big:
  mtu=1500`.

These supplemental TCP checks use four flows and one run per IP family.

| Check | IPv4 Gbps | IPv6 Gbps |
|---|---|---|
| Jumbo 9000 hairpin | 5.871 | 5.330 |
| TCP 9000 to 1500 egress | 2.472 | 1.751 |

- TCP PMTUD, both endpoints at 9000 and router egress `vtnet3` at 1500:
  initial MSS 8948 (IPv4) and 8928 (IPv6). The client route cache
  learned `mtu 1500` in both families. This proves PMTUD, not only MSS
  negotiation.

The managed WAN and LAN interfaces, `bridge0`, and the jail interfaces
stayed at MTU 1500 for all checks. Jumbo frames used only the temporary
test interfaces. The stage service checks passed again after the
combined apply:

- DHCPv4 DORA: server `192.168.0.67` issued lease `192.168.0.153`.
  The gateway and DNS address is `192.168.0.1`.
- IPv4 and IPv6 DNS over UDP and TCP: `vm1` returns A `172.16.228.1`
- AdGuard Home on port 8080: HTTP `302` to `/login`.

The remote cleanup is complete. The temporary benchmark VMs 4101, 4102,
4111, and 4112 are destroyed. On VM 4000 the temporary `net2`/`net3`
links are removed, and the VM cold-booted. `vmbr4` is deleted after an
empty-port assert. The original `/etc/pf.conf` is restored, and the host
temporary files are removed.

A final cold boot passed its checks. The router answered DHCP DORA,
IPv4 and IPv6 DNS over UDP and TCP, AdGuard Home HTTP `302`, and
1500-byte pings. The boot shows 4 workers, `bindthreads 1`, and
`dispatch direct`, with 4 queue pairs on both main NICs. The final
targeted tuning play and the bootstrap rerun each changed 0 tasks,
and both syntax checks passed.

### Targeted tuning run on a deployed router

When the production router is already fully deployed, the prerequisite
is one completed full production run of `just ansible-playbook router.yml`.
Use the direct production inventory:

```
just ansible-playbook router.yml --tags network_tuning
```

The targeted tuning run applies the network and boot-profile tasks. It
persists the boot loader keys and bridge PF sysctls, including the bhyve
nested-VMX setting, and reports a pending reboot for boot-only changes. It
installs the managed `apply-network` script, runs host-network activation,
converges jail runtime/forwarding state, waits for the activation sentinel,
and confirms the management reconnect.

The targeted run skips package bootstrap and install, DNS seed, service
configuration migration, jail creation, storage discovery, and VM power
operations. It needs no access to the external package catalog. The full run
without the tag remains the full convergence path and needs repo HTTPS.

For an isolated lab target only, if SSH connections time out, use the
explicit staging override with cold connections and no pipelining:

```
env ANSIBLE_SSH_ARGS='-C -o ControlMaster=no -o ControlPersist=no' just ansible-playbook router.yml -e @staging.yml --tags network_tuning -e ansible_pipelining=false -T60
```

This recipe is a transport workaround for a shared, loaded lab host. It
is not a network tuning change, and it does not fix a bug. The normal
multiplexed transport stays the default for all other runs.

### Apply and roll back

The VM stop and start is manual and requires its own approved outage.
Do not refresh the firstboot seed for tuning. Proxmox can detach and
reattach a NIC when a queue value changes, so change queues only while
the VM is stopped. Record live host/VM identity and every NIC property
before hypervisor work; these instructions do not establish bridge mapping.

1. Record the current state. On the router run `sysctl net.isr.maxthreads
   net.isr.numthreads net.isr.bindthreads net.isr.dispatch` and
   `netstat -Q`. From the controller run
   `ssh -o BatchMode=yes -i /home/josh/.ssh/ansible@ops.jseba.dev ansible@172.16.228.2 "sudo -n qm config 4000"`.
   Keep the `qm config` output. The NIC lines are the rollback source.
2. Apply the kernel keys first. Run
   `just ansible-playbook router.yml --tags network_tuning`.
   The play prints `REBOOT PENDING` while the running kernel still holds
   the old netisr values.
3. Stop the VM. On pve1 as `ansible` with `sudo -n`, run
   `sudo -n qm shutdown 4000`, then `sudo -n qm wait 4000`.
4. While the VM is stopped, set `queues=4` on both recorded NIC lines
   with `qm set 4000`, preserving every other NIC property. Keep
   `router_virtio_queues=4` consistent with that intended setting.
   Do not run bootstrap to make this production tuning change.
5. Start the VM. On pve1 run `sudo -n qm start 4000`. The start loads
   the new loader keys and the new queues.
6. Confirm on the router: `net.isr.maxthreads: 4`, `net.isr.numthreads:
   4`, `net.isr.bindthreads: 1`, `net.isr.dispatch: direct`. The kernel
   resolves `-1` to the CPU count, so `maxthreads` shows `4`. `netstat
   -Q` shows 4 workstreams and no drops at idle. `qm config 4000` shows
   `queues=4` on both NICs.

CAUTION: Do not use the `pre-ansible` snapshot for a tuning rollback. It
erases the deployed router state.

Roll back one key at a time, and confirm after each step with the
commands from step 1:

- `net.isr` keys: set the managed `router_network_loader_tunables` values back
  to `1` and `0`. Run
  `just ansible-playbook router.yml --tags network_tuning`.
  Stop and start the VM under the approved outage; do not run bootstrap.
  Removed loader keys return at the next apply. Keep the other
  `/boot/loader.conf` keys. The separate `router_bhyve_loader_tunables` list owns the
  `hw.vmm.vmx.use_apic_vid` nested-VMX setting.
- `queues=4`: set `router_virtio_queues=1`. Run
  `just ansible-playbook router.yml --tags network_tuning`.
  Stop the VM, restore `queues=1` on both recorded NIC lines with
  `qm set 4000` while preserving all other properties, then start it.

### References

- FreeBSD 15.1 `netisr.c`:
  <https://raw.githubusercontent.com/freebsd/freebsd-src/releng/15.1/sys/net/netisr.c>
- `vtnet(4)`:
  <https://man.freebsd.org/cgi/man.cgi?query=vtnet&sektion=4&format=ascii>

## Tailscale Authorization

Historically, the isolated staging Tailscale jail showed `NeedsLogin`.
The operator left it signed out; that lab did not verify authenticated
VPN connectivity. The role prints or reuses the login URL when run.
Do not store that ephemeral URL here. Staging advertises no routes or exit node.

Set `router_services_tailscale_auth_key` in `host_vars/router.sops.yaml`
with `just sops edit host_vars/router.sops.yaml`, or authorize interactively
from the printed login URL. The role writes the auth key to a temporary
`0600` file inside the jail and always removes it. If the variable is absent
or empty, the role uses the interactive path. Do not reuse the old XML auth
key.

## AdGuard Home UI Access

Production AdGuard Home is at `172.16.0.53` and `fd26:a8:6010::53`.
Local zones point to dnsmasq; the default upstream points to Unbound.
The original AdGuard Home password hash is retained in the configuration.

Use an SSH forward from the controller:

```
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev -N -L 18080:172.16.0.53:8080 ansible@172.16.0.1
```

Then open `http://127.0.0.1:18080` in a browser and log in with the original
AdGuardHome password. SSH root login is not allowed.

## Omada Controller

The router's `omada` jail runs the native FreeBSD `net-mgmt/omada5`
package with packaged Java and MongoDB. Omada migrates from the separate
controller server, not the OPNsense export. Its service/data/device
migration is pending the next maintenance window. Routine router
convergence does not restore controller data, adopt devices, register a
cloud account, or authorize old-controller shutdown.

Production target addresses are `172.16.0.69` and `fd26:a8:6010::69`;
isolated staging uses `192.168.0.69` and `fd26:a8:4000::69`. The separate
controller retains its reservation at `172.16.48.2`; that reservation is
not proof of its runtime endpoint. Do not remove it during this cleanup.

The playbook installs and starts the controller. It does not create
controller credentials and does not complete the setup wizard. Keep the
initial setup and all controller credentials outside this repository.

### Omada Controller UI Access

Use an SSH forward from the controller host:

```
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev -N -L 18043:172.16.0.69:8043 ansible@172.16.0.1
```

Then open `https://127.0.0.1:18043/` in a browser. The controller uses the
default self-signed certificate, so the browser shows a certificate
warning. Accept the warning for this local tunnel. SSH root login is not
allowed. A fresh setup page was the historical isolated staging end state.

### Omada Ports and Services

MongoDB listens only on the jail loopback address `127.0.0.1:27017`. It is
not reachable from the LAN. Do not confuse it with the upstream bundled
database port `27217`.

The controller offers these LAN-side services:

| Port | Protocol | Purpose |
|---|---|---|
| `8043` | TCP | Controller management UI over HTTPS |
| `8088` | TCP | Controller management UI and Portal over HTTP |
| `8843` | TCP | Portal over HTTPS |
| `29810` | UDP | Device discovery |
| `29811`–`29816` | TCP | Device management |
| `27001` | UDP | Discovery by the Omada app |

These ports serve the LAN bridge. This table is not a request for WAN
exposure.

### Port and Platform Limits

The FreeBSD port replaces the bundled Linux libraries with native
libraries. Some controller features depend on those bundled libraries and
do not work here. PDF export is the known gap. Full AP management
compatibility is not proven before the later LAN-side migration.

During staging verification with `omada5-5.15.24.19_3`, `service omada
stop` logged that the controller exited but then waited over ten minutes
for the Java process to exit. A test-only `SIGKILL` was needed to unblock
the recovery run. Restarting through the playbook restored the setup page
without restarting MongoDB. Treat the package's graceful stop path as
unverified for this build; this test used only fresh staging data.

### Deferred Omada data and device migration

No Omada data or device migration is authorized by this cleanup. For the
separately approved maintenance-window procedure, use
[Phase 2 — Omada controller migration](CUTOVER.md#phase-2--omada-controller-migration).

References:

- TP-Link controller migration and backup compatibility:
  <https://www.tp-link.com/us/document/13126/>
- TP-Link Omada controller ports:
  <https://www.tp-link.com/us/document/13090/>
- FreeBSD port `net-mgmt/omada5`:
  <https://www.freshports.org/net-mgmt/omada5/>

## Kanidm SSO (kanidm.jseba-auth.dev)

The `kanidm` jail runs the FreeBSD package `kanidm-server`. It serves the
private origin `https://kanidm.jseba-auth.dev` to LAN and Tailscale clients
only. The daemon terminates TLS itself. No reverse proxy exists in this
design. Kanidm is a new service. It does not migrate from the OPNsense
export. Account enrollment and OAuth/OIDC client configuration stay
outside this deployment.

### Address, port, and DNS contract

Staging addresses are `192.168.0.70` and `fd26:a8:4000::70`. Production
defaults are `172.16.0.70` and `fd26:a8:6010::70` in
`group_vars/routers.yml`. The daemon binds port `8443` on both addresses.

Host PF translates HTTPS on bridge ingress only. The sources are the LAN
prefixes and the tailnet prefixes. Clients keep the canonical origin on
port `443` and never see `8443`. No WAN redirect, port 80, LDAP, or
replication listener exists:

```
rdr on $lan_if inet  proto tcp from { $lan_net,  100.64.0.0/10       } to $kanidm_v4 port 443 -> $kanidm_v4 port 8443
rdr on $lan_if inet6 proto tcp from { $lan_net6, fd7a:115c:a1e0::/48 } to $kanidm_v6 port 443 -> $kanidm_v6 port 8443
```

The target port renders from `router_jail_kanidm_https_port`. The WAN
HTTPS policy and the Plex redirect stay unchanged.

DNS uses exact overrides in `host_vars/router.yml`:
`kanidm.jseba-auth.dev` resolves A to the jail IPv4 and AAAA to the jail
IPv6. An exact entry beats the preserved `*.jseba-auth.dev` wildcard.
The wildcard still returns `10.0.0.12` for every other name. Public DNS
keeps no exact A or AAAA record for `kanidm`. Only ACME TXT records are public.
The existing AdGuard forwarding for this zone is unchanged.

### Jail restrictions and state

The jail uses devfs ruleset `4` and securelevel `2`. It has no BPF,
tun, PF, or disk access, and no ZFS delegation. The stock ruleset still
exposes the `/dev/zfs` device node. The host keeps `jailed=off`, so
`zfs list` inside the jail shows no datasets. Its `jail.conf` stanza
disables raw sockets, chflags, mounts, `socket_af`, child jails, and
SysV IPC, with `enforce_statfs=2`. In-jail IPv4 and IPv6 forwarding persist as `0` and
apply live after the configuration restart. The dnsmasq and Tailscale
forwarding policy stays unchanged. The jail keeps
`sshd_enable="NO"` and `syslogd_flags="-ss"`. The play stops an
already-running jailed sshd. The host SSH service is untouched. These
values were observed on the historical isolated stage jail and persisted
across a jail restart; they are not a fresh production observation.

The daemon state and permissions inside the jail:

| Path | Owner:group | Mode |
|---|---|---|
| `/usr/local/etc/kanidm` | `root:kanidmd` | `0750` |
| `/usr/local/etc/kanidm/config.toml` | `root:kanidmd` | `0440` |
| `/usr/local/etc/kanidm/tls` | `root:kanidmd` | `0750` |
| `/usr/local/etc/kanidm/tls/releases` and its generation directories | `root:kanidmd` | `0750` |
| `fullchain.pem` and `privkey.pem` | `root:kanidmd` | `0440` |
| `/var/lib/kanidmd` and `/var/lib/kanidmd/backups` | `root:kanidmd` | `0770` |
| `/var/run/kanidmd` | `kanidmd:kanidmd` | `0700` |

The daemon reads configuration and TLS content and cannot write it. It
writes only the database, the backups, and the runtime directory.
Host-side file operations use the numeric `kanidmd` UID/GID, resolved
through `jexec`. The play reuses the packaged account. It never creates
a second `kanidm` account. Existing database files keep their
ownership. The play strips only world permission bits from them. The rc
start recreates `/var/run/kanidmd` as `kanidmd:kanidmd` mode `0700`
with `umask 077` and `ulimit -c 0`. The play also enables the packaged
log rotation: 7 files, 1000 KiB, `@T00`, flags `JC`, HUP to the
supervisor PID, no daemon restart.

### Certificate privilege separation

Three principals separate the certificate work:

- `root` runs `/usr/local/sbin/kanidm-acme` (mode `0700`). It validates certificates, installs generations, and reloads the daemon.
- `_lego` runs the client `/usr/local/libexec/kanidm-acme-client` (installed `root:_lego`, mode `0550`). It issues certificates and holds no sudo, jail, or service-control rights.
- The jailed `kanidmd` account reads its certificate files. It cannot read the host ACME credentials.

Lego state lives in `/var/db/kanidm-acme/staging` and
`/var/db/kanidm-acme/production`, owned `_lego:_lego`, mode `0700`.
Certificate output is read as `_lego` and written by `root` into a
root-owned `0700` capture directory. No `_lego` write window and no
privileged read through a planted symlink exists.

### ACME credentials

Lego requires a Cloudflare API token with `Zone:Read` and `DNS:Edit`,
scoped to `jseba-auth.dev` only. Never use the Global API Key. The play
installs the token and the ACME account email as root-owned `0440`
files: `/usr/local/etc/kanidm-acme/cloudflare-token` and
`/usr/local/etc/kanidm-acme/email`. The secret tasks use `no_log`. The
token never appears in argv, templates, output, or the jail. Lego
receives only `CF_DNS_API_TOKEN_FILE`.

Set `router_services_kanidm_cloudflare_api_token` and
`router_services_kanidm_acme_email` in `host_vars/router.sops.yaml` with
`just sops edit host_vars/router.sops.yaml`.

Retention rule: a nonempty supplied value is installed. An absent or empty
variable retains an existing nonempty stored file. Without a supplied value
or stored file for each credential, the play fails before certificate
issuance or service enablement. Reruns retain the token, the email, the
database, and the active certificate.

### Deployment

Production convergence uses the direct inventory:

```
just ansible router -m ansible.builtin.ping
just ansible-playbook router.yml
```

Only for an isolated target, use `router.yml -e @staging.yml` (and add
`-e @staging.yml` to the ad hoc ping). The override selects
`192.168.0.70` and `router_staging=true`; never use it on production.
The play orders the work:

1. `kanidm-server` install and binary checks in the jail.
2. Numeric `kanidmd` UID/GID resolution and protected state directories.
3. The identity-domain guard over any existing database.
4. The jail service policy: sshd off and syslogd `-ss`.
5. Host `lego` and `curl`, credential enforcement, one-time staging issuance, production issuance or reconcile.
6. Configuration render, `configtest` as `kanidmd`, rc enablement, convergence, trusted HTTPS checks.

A credential or certificate failure stops the play before step 6. The
rc service is never enabled without a validated production certificate.
Convergence follows the Omada pattern: restart for package or
configuration changes, start a stopped daemon, and leave an unchanged
running daemon untouched.

### ACME lifecycle

Staging runs once. The first play run performs one staging issuance. The
wrapper validates its hostname and key match. Its output is never copied
into the jail. The root-owned marker
`/usr/local/etc/kanidm-acme/staging-verified` records completion, so
`_lego` cannot pre-plant it. Later runs skip staging.

Version support: the play detects the installed Lego version once and
renders only its command form. Lego 5.x uses `run` with the default ARI
renewal schedule. Lego 4.26 or later in major 4 puts connection options
before the subcommand, uses `ec256`, and renews with `renew --dynamic`.
Any other version fails the play with its observed version. Do not
switch package repositories or build the client on the router.

DNS-01 propagation checks use both authoritative servers and the public
recursive resolvers `1.1.1.1` and `9.9.9.9`. The Cloudflare provider
timeout is 2100 seconds. The zone's negative DNS cache lifetime is 1800
seconds, so a cached NXDOMAIN can outlast Lego's 120-second default.
The longer timeout permits that cache to expire without disabling checks.

Renewal: cron runs `/usr/local/sbin/kanidm-acme renew` at 17 minutes
past 03:00 and 15:00 (`/etc/cron.d/kanidm-acme`). It uses the persisted
token and email on the router. No controller, Talos, or Tailscale path
is involved. Lego's optional weekly periodic runner is not enabled. The
cron entry does not redirect output, so mail reports failures.

Transactional deployment: the wrapper validates each candidate with
OpenSSL before any switch. The checks are key match, hostname, validity,
full-chain trust against the system CA bundle, and a staging-issuer
rejection. Valid output installs as a generation under
`/usr/local/etc/kanidm/tls/releases/`, named by the SHA-256 leaf
fingerprint. The wrapper installs the `releases` directory itself as
`root:kanidmd` mode `0750` before it creates a generation. The
`current` and `previous` links under `tls/` are
relative symlinks. A changed target preserves the old target as
`previous` before `current` switches with atomic `mv -fh`. A
non-symlink `current` or `previous` aborts the run. When the daemon
runs, the wrapper compares its served fingerprint with the new
certificate and reloads only on drift. Matching files alone do not
prove that a previous reload completed. `service kanidmd reload` sends
SIGHUP. The database never restarts for a certificate change. The
wrapper polls direct port `8443` until the daemon presents the new
fingerprint over trusted TLS. A failed reload restores the previous
link and certificate and reports the failure.

Operator commands on the router:

```
/usr/local/sbin/kanidm-acme renew    # production issuance when due, then deploy
/usr/local/sbin/kanidm-acme deploy   # redeploy existing validated output, no issuance
```

Use `deploy` to replay a stopped jail or a failed reload without
issuing anything. A missing jail root fails without creating
replacement structure. The wrapper never starts a stopped jail or
service, and it never installs a fallback certificate.

### Break-glass account recovery

CAUTION: Run recovery only in a private operator terminal. Store each
generated password in your password manager. Recovery is never
automated on playbook runs, never captured in Ansible logs, and never
committed:

```
jexec kanidm /usr/local/libexec/kanidmd recover-account --config-path /usr/local/etc/kanidm/config.toml admin
jexec kanidm /usr/local/libexec/kanidmd recover-account --config-path /usr/local/etc/kanidm/config.toml idm_admin
```

### Backups

The daemon writes online backups daily at 22:00 jail-local time to
`/var/lib/kanidmd/backups`. It keeps `7` versions and compresses with
gzip. These local backups are not an off-host disaster-recovery system.

Offline backup requires a stopped daemon. Run this command on the FreeBSD host:

```
(
  set -eu
  jexec kanidm service kanidmd stop
  trap 'jexec kanidm service kanidmd start' EXIT
  jexec -U kanidmd kanidm /bin/sh -c \
    'umask 077; exec /usr/local/libexec/kanidmd database backup -c /usr/local/etc/kanidm/config.toml /var/lib/kanidmd/backups/manual-backup.json.gz'
)
```

The command writes gzip-compressed JSON. Check its compression and JSON syntax without showing identity data:

```
jexec kanidm gzip -t /var/lib/kanidmd/backups/manual-backup.json.gz
jexec kanidm gzip -cd /var/lib/kanidmd/backups/manual-backup.json.gz |
  /usr/local/bin/python3.11 -c 'import json,sys; json.load(sys.stdin)'
```

The jailed `kanidmd` account uses a dedicated login class. It keeps umask
`077` and core dumps disabled after `daemon -u` changes identity.

CAUTION: Never run the offline `database backup` while Kanidm runs.
A failed stop aborts the subshell before the backup runs. After a
successful stop, the EXIT trap restarts the service even when the backup fails.

### Verification and limits

These are historical isolated staging verification recipes and results,
not current production proof. Run staging recipes only against an
isolated rebuild target. Backend checks use trusted TLS on the canonical
origin (no `-k`, no staging CA). Host-local probes bypass PF:

```
curl --fail --silent --show-error \
  --connect-to sso.jseba-auth.dev:443:192.168.0.70:8443 \
  https://sso.jseba-auth.dev/status
```

Expect `true`. Check the IPv6 backend with the bracketed address
`[fd26:a8:4000::70]:8443`.

Prove real port `443` from a LAN-side source. From the Proxmox host on
`vmbr2` (`192.168.0.254/24`):

```
curl --fail --silent --show-error \
  --resolve sso.jseba-auth.dev:443:192.168.0.70 \
  https://sso.jseba-auth.dev/status
```

Repeat from an IPv6-capable staging client against `fd26:a8:4000::70`.

Query the stage resolver for the new records:

```
dig @192.168.0.1 sso.jseba-auth.dev A +short      # 192.168.0.70
dig @192.168.0.1 sso.jseba-auth.dev AAAA +short   # fd26:a8:4000::70
dig @192.168.0.1 idp.jseba-auth.dev A +short      # 10.0.0.12, wildcard preserved
```

On the historical isolated stage, the resolver answers matched these
values, and loaded PF rules translated bridge-ingress `443` for LAN and
tailnet sources only. HTTPS to WAN address `172.16.1.186` timed out.

To prove the `443` translation before a certificate exists, run a
temporary plain HTTP listener on jail port `8443` and fetch it through
port `443` from a LAN client. Expect a fixed marker. Remove the
listener afterwards. This method proves PF translation only. It never
proves TLS or the Kanidm service.

These limits stay separate:

- A direct `8443` success does not prove the `443` translation.
- A browser on the staging LAN must open `https://sso.jseba-auth.dev`
  with the stage resolver. Expect the sign-in page and a trusted
  certificate. If no staging browser exists, report visual verification
  as unexercised. Do not substitute an HTTP fetch.
- The stage advertises no Tailscale subnet routes. Do not enable routes
  for a smoke check. That lab did not exercise authenticated Tailscale.
- These staging results do not establish production acceptance.

Domain guard: the play refuses an automatic domain or origin change
while a database exists. It also refuses a first managed configuration
over a database with no readable configuration. A domain rename breaks
WebAuthn credentials, OAuth/OIDC clients, and SPNs. It requires an
operator-driven `kanidmd domain rename` under separate authorization.

Historical acceptance state, observed on the isolated stage on 2026-11-11:
the staging DNS answers match the jail addresses and preserve the wildcard.
The staging ACME issuance passed. Let's Encrypt issued the production
certificate, which expires on 2027-02-09. The service runs with that
trusted certificate. Direct IPv4 and IPv6 backend checks pass.
LAN-side IPv4 and IPv6 requests through port `443` return `true`.
The browser loads the canonical sign-in page over trusted TLS through
a temporary SSH tunnel from the Proxmox staging interface. No certificate
verification bypass was used. The renewal cron entry is installed.
Public DNS has no SSO A, AAAA, or remaining challenge TXT record.

A disposable jail ran the real Kanidm 1.11.0 binary with temporary CA
certificates: 117 assertions passed. They covered certificate rotation,
unchanged native PID, no-signal reconciliation, invalid-chain/key/staging/
expired rejection, rollback, stopped-jail deployment, packaged rc startup,
read-only configuration/TLS, private runtime state, and gzip JSON backups.
The disposable jail, mounts, aliases, certificates, and database were removed.

The Tailscale path and an actual production renewal were unexercised in
these historical checks; they do not replace live acceptance evidence.

## PXE Network Boot

The role defaults to disabled; production host variables enable HTTP boot
only for host NIC MACs derived from `idrac_talos_enrollment` in the canonical
iDRAC inventory. Always load **both** inventories (global defaults are unchanged):

```sh
just ansible-playbook -i inventory.yml -i idrac-inventory.yml router.yml --limit router --tags router_dnsmasq
```

The existing dnsmasq jail also runs nginx, listening only on its mode-derived
LAN IPv4 port 80. Only GET/HEAD `/ipxe.efi` is served; other paths return 404.
There is no TFTP, proxyDHCP, new jail, or firewall opening. The loader is
downloaded by the router from `https://boot.ipxe.org/x86_64-efi/ipxe.efi`
with TLS verification and pinned SHA-256
`36181cff986a155f96b9153a3f08f1254e9ef1d78395ef3ba5d1e56b498ef033`.
Its host path is
`<router_bastille_root>/jails/dnsmasq/root/usr/local/share/httpboot/ipxe.efi`,
owned by `root:wheel` with mode `0644` under a `0755` directory.
Checksum/download failures stop before DHCP changes. A changed upstream
artifact requires deliberate review of the pin, never automatic acceptance.

Enabled configuration requires a loaded, nonempty Talos enrollment group,
a nonempty duplicate-free list of full unicast MACs, nonempty HTTP(S) loader/script
URLs without commas or whitespace, a full SHA-256 checksum, and a safe
absolute HTTP root other than `/` without traversal. nginx is validated,
started/reloaded and probed locally before boot advertisements are rendered;
dnsmasq still passes `--test` before restart.

Allowlisted HTTP firmware must report architecture 16 and `HTTPClient`:
it receives option 60 `HTTPClient` and the local loader URL in both option
67 and the BOOTP file field. `dhcp-no-override` prevents duplicate option 67.
Allowlisted iPXE clients reporting architecture 7, 9 or 16 instead receive
the exact Factory Talos v1.14.6 script configured in `host_vars/router.yml`.
The script, kernel and initramfs remain on verified upstream HTTPS; no join
material is cached locally. iPXE never receives the loader again.
Other MACs (including iDRACs), legacy BIOS, ARM and conventional UEFI PXE
firmware retain ordinary DHCP without boot advertisements.

To withdraw boot advertisements and then stop/disable nginx, rerun the same
scoped command with `-e router_services_pxe_enabled=false`; persist that flag
in host variables when rolling back. Assets remain on disk, and disabled
runs do not download assets or create the HTTP root.

Before powering on a server, prove the served hash, HTTP GET/HEAD response,
DNS, and actual DHCP OFFER selection (including negative cases), and confirm
no UDP 69 listener. These are not boot proof: the canary must demonstrate
firmware HTTP -> iPXE HTTPS -> Talos maintenance mode and matching Omni
identity before another host proceeds. Persistent BIOS/disk-first boot
policy and explicit one-time operations belong to Ansible/OpenManage.
Enrollment preserves every disk and does not install Talos or create/assign
a cluster; RAID creation is a separate opt-in storage workflow, not enrollment.
Use `staging.yml` only on isolated targets.

## Verification and Limits

### IPv6 router advertisements

`router_services_ipv6_ra_enabled` defaults to `true` in `router_dnsmasq` for
generic role users, but production `host_vars/router.yml` explicitly sets it
to `false`. False removes both `enable-ra` and the SLAAC/`ra-names` range:
the [dnsmasq manual](https://thekelleys.org.uk/dnsmasq/docs/dnsmasq-man.html)
states that `slaac` itself enables advertisements, so removing only
`enable-ra` is insufficient. DNS, DHCPv4, the stateful DHCPv6 pool and
DHCPv6 DNS/search options remain enabled. The existing template restart
handler applies the change; do not stop the whole dnsmasq service.

Keep production RA disabled until actual IPv6 routes to external destinations
and the correct advertised router are verified. Re-enablement is an explicit
reviewed configuration change, never automatic. dnsmasq normally advertises
its own relevant link-local address as the default router; the jail's address
must not be mistaken for the host router's address.

Disabling advertisements does not immediately invalidate existing client
state. Upstream dnsmasq's [SIGTERM handler](https://github.com/imp/dnsmasq/blob/master/src/dnsmasq.c)
exits without sending a zero-lifetime withdrawal. Existing default routes,
SLAAC addresses and RDNSS may remain until their previously advertised
lifetimes expire; DHCPv6 leases/DNS remain intentionally available. Check
client route lifetimes and fresh boot behavior rather than assuming a service
restart flushes clients.


Historical stage checks, from an isolated Linux client (not production proof):

- DHCPv4 obtains a lease, gateway and DNS at `192.168.0.1`
- IPv4 NAT ping to `1.1.1.1` passes
- Static DNS `vm1` returns `172.16.228.1` over UDP
- `idp` returns `10.0.0.12`; the `jseba-auth.dev` wildcard returns `10.0.0.12`
- Dynamic hostname A and PTR resolve
- DNS over TCP to public `example.org` passes
- Ad blocking resolves `ad.doubleclick.net` to `0.0.0.0`
- DHCPv6 hands out a lease with lifetime `4000` and DNS at the gateway
- Router advertisements provide SLAAC and the default via dnsmasq
- IPv6 client NAT to the old router `fd26:a8:6010::1` passes
- DNS to the WAN address `172.16.1.186:53` times out (expected isolation)
- AdGuard Home returns HTTP 302 to `/login.html`
- The QEMU guest agent `network-get-interfaces` works

The production configuration was also tested on a separate isolated VNET
bridge with no physical NICs. This was not the production network.

- A DHCPv4 DORA assigns `172.16.48.6` to the LDAP MAC `bc:24:11:9d:2d:d3`.
  The permanent A record resolves before the lease begins.
- DHCPv6 SOLICIT and ADVERTISE, then REQUEST and REPLY, assign an address
  from the `fd26:a8:6010:1::/80` pool. The address is valid and preferred
  for 4000 seconds.
- The source DHCPv6 pool stays unchanged.

The FreeBSD routed bridge keeps a link-local (LL) address. The role sets
`ipv6_auto_linklocal` to install the `fe80::` scope. The scope lets the
bridge answer NDP from the forwarding jails. A cold-cache client IPv6 check
failed before this change. After the flag and a dnsmasq jail NDP flush, all
3 old-router NAT pings passed. No manual neighbor warmup was needed.

The PF state policy is `if-bound`. This policy is required for the VNET
router hop. These historical checks did not test public IPv6 Internet
access or a full production cutover.

An actual PF capture verifies SNAT at the LAN receiver. Injected
tailnet-source fixtures translate to the stage addresses: the CGNAT source
range `100.64.0.0/10` maps to `192.168.0.68`, and the `fd7a:115c:a1e0::/48`
source maps to `fd26:a8:4000::68`. PF redirects allow LAN and tailnet
source prefixes.

Verified gateway DNS: real UDP and TCP queries from the temporary source
aliases `100.127.255.254` and `fd7a:115c:a1e0::ffff` in the Tailscale VNET
jail, sent to the gateway addresses `192.168.0.1` and `fd26:a8:4000::1`,
return `vm1.int.jseba.dev=172.16.228.1`. This proves the packet path only.
It is not a proof of authenticated Tailnet traffic or a VPN session.

Get guest network interface details from the Proxmox guest agent. Run this
from the controller:

```
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev ansible@172.16.228.2 "sudo -n qm guest cmd 4000 network-get-interfaces"
```

The `qm cloudinit dump` command shows the generated v1 seed, not the custom
v2 seed. The actual ISO and guest use the custom v2 seed instead.

The historical stage did not prove these:

- Tailscale authentication
- Production cutover
- A fully tested production WAN

## Isolated Rebuild Rollback

CAUTION: These commands are only for a verified isolated rebuild target
with a recorded `pre-ansible` snapshot. Never run them on the deployed
production VM: they erase its state. Production recovery requires a
separately approved plan and verified backups.

Run on the verified isolated target's Proxmox host, one command per line:

```
sudo -n qm stop 4000
sudo -n qm rollback 4000 pre-ansible
sudo -n qm start 4000
```

The `pre-ansible` snapshot must be created manually before an isolated
deployment; the playbook does not create it. The historical stage had
one. On a fresh isolated VM, check before creating it:

```
sudo -n qm listsnapshot 4000
sudo -n qm snapshot 4000 pre-ansible
```

List snapshots first. Create the snapshot only if it is absent.

The `pre-ansible` snapshot is not a tuning rollback. Tuning has a per-key
rollback in the Network Performance Tuning section.

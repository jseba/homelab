# Kosmos FreeBSD Router — Staging Runbook

This repo migrates the OPNsense router services to a native FreeBSD 15.1
router that Ansible manages. This document covers the **staging-only**
deployment. Production cutover is **not** part of this runbook.

## Scope

The new router replaces the OPNsense services:

- Firewall and IPv4 NAT
- DHCPv4, served by dnsmasq
- AdGuard Home, the primary DNS and ad filter
- Unbound, the recursive DNS resolver
- Tailscale

The current source OPNsense router (`172.16.0.1`) stays unchanged. The stage
runs on an isolated LAN. The stage never advertises production routes or the
Tailscale exit node.

The migration includes only the stage deployment. You must approve production
cutover separately, after you disconnect the old gateway and DHCP server.

The stage accepts a fresh DHCP lease database. Downstream DHCPv6 prefix
delegation is removed. The LDAP host moves from `172.16.48.5` to `172.16.48.6`
to fix a collision with `access`.

## Architecture

The FreeBSD router runs as VM 4000 on Proxmox, host `pve1`
(`172.16.254.1`). The VM has 4 CPUs, 12 GiB of RAM, and 60 GiB of storage
from the `local-zfs` pool.

| Interface | Purpose | Hypervisor bridge |
|---|---|---|
| `vtnet0` | WAN | `vmbr2` (old LAN) |
| `vtnet1` | LAN | `vmbr3` (isolated) |

Source OPNsense and the stage are separate. The stage LAN bridge `bridge0`
carries `vtnet1`.

The route from the controller to the router goes through the Proxmox jump
host. The Proxmox alias `vmbr3` has `192.168.0.254/24`. This alias is
runtime-only, so rerun the bootstrap after a hypervisor reboot restores it.

Service jails run under Bastille and use these addresses:

| Service | IPv4 | IPv6 |
|---|---|---|
| dnsmasq | `192.168.0.67` | `fd26:a8:4000::67` |
| unbound | `192.168.0.54` | `fd26:a8:4000::54` |
| adguard | `192.168.0.53` | `fd26:a8:4000::53` |
| tailscale | `192.168.0.68` | `fd26:a8:4000::68` |
| omada | `192.168.0.69` | `fd26:a8:4000::69` |

The LAN address is `192.168.0.1/24`, IPv6 `fd26:a8:4000::1/64`. This is the
staging override. Production network defaults (WAN and LAN interfaces,
addresses, pools) live in `roles/freebsd_router/defaults/main.yml`.
Migrated service data (static reservations, DNS overrides, the AdGuard
source path, Tailscale state) lives in `host_vars/router.yml`.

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
The runtime auth key comes from the `TS_AUTHKEY` environment or an
interactive login.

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

Run all Ansible commands from the ansible directory:

```
cd /home/josh/Sources/kosmos/ansible
```

The controller repo root is `/home/josh/Sources/kosmos`. The SSH inventory
host is `router` under the `routers` group. It uses a ProxyCommand through
the Proxmox jump host. The Python interpreter is `/usr/local/bin/python3.11`.

Before you deploy, the controller key pair must exist. The private key is at
`/home/josh/.ssh/ansible@ops.jseba.dev`, and the matching `.pub` file must
sit beside it. The collection install does not create this key.

The image uses FreeBSD native `nuageinit` (NoCloud v2), not Python
cloud-init. A first-boot console rearm is required when `nuageinit` was
disabled or the guest lacks sudo. The seed console commands are:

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

Install the collection:

```
ansible-galaxy collection install -r requirements.yml
```

Run when seed or bootstrap work is needed, or after a hypervisor reboot:

```
ansible-playbook bootstrap.yml
```

If the NIC queue values need a change, stop VM 4000 before you run the
playbook. The value of `router_virtio_queues` must be a whole number
from 1 up to the total core count (cores times sockets) in the live VM
config. A seed run that must stage on a running VM can set
`bootstrap_set_virtio_queues=false`. The bootstrap never powers the VM.

After the seed, a full VM stop and start is manual, so the `host` CPU (nested
VMX) applies. The stage playbook then hands off to Ansible. It removes the
obsolete `/etc/rc.conf.d/{network,hostname,routing}` files, disables
`nuageinit` and `rtsold`, and manages the network centrally. `dhcpcd` is the
only WAN IPv6 client; the base SYNCDHCP handles WAN IPv4.

## Deploying the Stage

The stage playbook requires `router_staging=true` and a non-production LAN
address. Use the stage file:

```
ansible-playbook router.yml -e @staging.yml
```

A full run is the initial provisioning path. It installs packages over HTTPS
from the external package catalog. For an already deployed router, use the
targeted tuning run in the "Network Performance Tuning" section.

Make sure that the router answers before you deploy:

```
ansible router -m ansible.builtin.ping
```

The services run inside Bastille. List the jails:

```
ansible router -b -m ansible.builtin.command -a 'bastille list'
```

## Nested KVM Tunable

The guest runs vm-bhyve. The first nested boot paused with a QEMU KVM
emulation error (`VMLAUNCH` failure `0f01c2`). The upstream cause is
tracked at
<https://gitlab.com/qemu-project/qemu/-/work_items/337>.

The VM `cpu` mode is `host` for nested VMX. `/boot/loader.conf` must set
`hw.vmm.vmx.use_apic_vid="0"`, which the playbook manages.

A reboot is required after this tunable change. The playbook applies it, but
the value loads only at boot.

Nested VM boot is verified. After a clean guest reboot, the value of
`sysctl hw.vmm.vmx.cap.virtual_interrupt_delivery` is `0`. A native
vm-bhyve CREATE and START of a new 256 MiB, 1 CPU UEFI guest succeeded. The
serial console shows the BHYVE 256 MB firmware boot manager (DeviceManager,
BootManager, Continue, Reset). The outer Proxmox VM stayed running during
this test. This is real nested guest execution. The test used no guest OS
workload. The temporary probe VM is removed. It is not a persistent
workload.

Boot persistence is verified after the reboot: the 4 service jails
autostart, and `bridge0` is the only interface that owns the LAN IPv4
`192.168.0.1`. `vtnet1` has no IP address. The higher-precedence cloud
network fragments are removed.

The vm-bhyve ZFS dataset is `zroot/vm` (mounted at `/var/vm`); the Bastille
dataset is `zroot/bastille`.

## Network Performance Tuning

This section lists the staged tuning. The targets are a 1 Gbps symmetric
WAN, a 10/25 Gbps server LAN, and ordinary clients. The measured lab
results and their scope are in this section.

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
hypervisor bridges `vmbr3` and `vmbr4`. The client `192.168.0.50` reaches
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

When the router is already fully deployed, use the targeted tuning run. The
prerequisite is one completed full run of the stage playbook
`ansible-playbook router.yml -e @staging.yml`.

```
ansible-playbook router.yml -e @staging.yml --tags network_tuning
```

The targeted tuning run applies only the network tuning tasks. It persists
the boot loader keys and the bridge PF sysctls. It reports a pending reboot.
It installs the managed `apply-network` script. Then it runs the normal
detached network activation. It waits for the activation sentinel and
confirms the management reconnect.

The targeted tuning run skips package bootstrap and install, the DNS seed,
service configuration migration, jail creation, and VM power operations. It
needs no access to the external package catalog. The full run without the
tag stays the initial provisioning path and needs repo HTTPS.

If Ansible SSH connections time out to this lab host, run the play with
cold connections and no pipelining:

```
env ANSIBLE_SSH_ARGS='-C -o ControlMaster=no -o ControlPersist=no' ansible-playbook router.yml -e @staging.yml --tags network_tuning -e ansible_pipelining=false -T60
```

This recipe is a transport workaround for a shared, loaded lab host. It
is not a network tuning change, and it does not fix a bug. The normal
multiplexed transport stays the default for all other runs.

### Apply and roll back

The VM stop and start is manual. The bootstrap applies NIC queue changes
only to a stopped VM. Proxmox can detach and reattach a NIC when a queue
value changes, so a running change would interrupt links. If a queue
change is pending while the VM runs, the bootstrap fails before any
change and tells you to stop, rerun, and start. If the queue values
already match, a bootstrap run on a running VM is a no-op.

1. Record the current state. On the router run `sysctl net.isr.maxthreads
   net.isr.numthreads net.isr.bindthreads net.isr.dispatch` and
   `netstat -Q`. From the controller run
   `ssh -o BatchMode=yes -i /home/josh/.ssh/ansible@ops.jseba.dev ansible@172.16.254.1 "sudo -n qm config 4000"`.
   Keep the `qm config` output. The NIC lines are the rollback source.
2. Apply the kernel keys first. Run
   `ansible-playbook router.yml -e @staging.yml --tags network_tuning`.
   The play prints `REBOOT PENDING` while the running kernel still holds
   the old netisr values.
3. Stop the VM. On pve1 as `ansible` with `sudo -n`, run
   `sudo -n qm shutdown 4000`, then `sudo -n qm wait 4000`.
4. Run `ansible-playbook bootstrap.yml` while the VM is stopped. The
   bootstrap applies the NIC queues through `router_virtio_queues=4`.
   If `bootstrap_set_virtio_queues` is false, add `queues=4` to both
   recorded NIC lines with `qm set 4000`. Preserve every other NIC
   property.
5. Start the VM. On pve1 run `sudo -n qm start 4000`. The start loads
   the new loader keys and the new queues.
6. Confirm on the router: `net.isr.maxthreads: 4`, `net.isr.numthreads:
   4`, `net.isr.bindthreads: 1`, `net.isr.dispatch: direct`. The kernel
   resolves `-1` to the CPU count, so `maxthreads` shows `4`. `netstat
   -Q` shows 4 workstreams and no drops at idle. `qm config 4000` shows
   `queues=4` on both NICs.

CAUTION: Do not use the `pre-ansible` snapshot for a tuning rollback. It
erases all staged migration work.

Roll back one key at a time, and confirm after each step with the
commands from step 1:

- `net.isr` keys: set the managed `router_loader_tunables` values back
  to `1` and `0`. Run
  `ansible-playbook router.yml -e @staging.yml --tags network_tuning`.
  Stop the VM. Run `bootstrap.yml`. Then start the VM. Removed loader
  keys return at the next apply. Keep the other `/boot/loader.conf`
  keys.
- `queues=4`: set `router_virtio_queues=1`. Run
  `ansible-playbook router.yml -e @staging.yml --tags network_tuning`.
  Stop the VM. Run `bootstrap.yml`. Then start the VM. Keep the
  recorded NIC lines for a manual `qm set` in case.

### References

- FreeBSD 15.1 `netisr.c`:
  <https://raw.githubusercontent.com/freebsd/freebsd-src/releng/15.1/sys/net/netisr.c>
- `vtnet(4)`:
  <https://man.freebsd.org/cgi/man.cgi?query=vtnet&sektion=4&format=ascii>

## Tailscale Authorization

The stage tailscale jail runs and shows `NeedsLogin`. The operator chose to
leave it signed out for staging; authenticated VPN connectivity is not
verified. The role prints or reuses the login URL when run. Do not store that
ephemeral URL in this document. The stage advertises no routes or exit node.

Provide the auth key at runtime without exposing it in shell history:

```
read -rsp 'Tailscale auth key: ' TS_AUTHKEY
printf '\n'
export TS_AUTHKEY
ansible-playbook router.yml -e @staging.yml
unset TS_AUTHKEY
```

Or authorize interactively from the printed login URL. The role writes the
auth key to a temporary `0600` file inside the jail and always removes it.
If `TS_AUTHKEY` is absent, the role uses the interactive path. Do not
reuse the old XML auth key.

## AdGuard Home UI Access

Staged AdGuardHome binds to `192.168.0.53` and `fd26:a8:4000::53`. Local
zones point to the dnsmasq jail; the default upstream points to the unbound
jail. The original AdGuardHome password hash is retained in the config and
loads at runtime.

Use an SSH forward from the controller:

```
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev -N -L 18080:192.168.0.53:8080 ansible@172.16.254.1
```

Then open `http://127.0.0.1:18080` in a browser and log in with the original
AdGuardHome password. SSH root login is not allowed.

## Omada Controller

The stage runs a fresh Omada SDN controller in the `omada` jail. The jail
runs the FreeBSD package `net-mgmt/omada5` with its packaged Java and
MongoDB. Omada moves from the separate controller server, not from the
OPNsense export. The stage imports no production controller data, adopts
no access points, and registers no cloud account.

The controller's staging addresses are `192.168.0.69` and
`fd26:a8:4000::69`. The separate production controller keeps its DHCP
reservation at `172.16.48.2`. Staging does not use that address and does
not change the reservation.

The playbook installs and starts the controller. It does not create
controller credentials and does not complete the setup wizard. Keep the
initial setup and all controller credentials outside this repository.

### Omada Controller UI Access

Use an SSH forward from the controller host:

```
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev -N -L 18043:192.168.0.69:8043 ansible@172.16.254.1
```

Then open `https://127.0.0.1:18043/` in a browser. The controller uses the
default self-signed certificate, so the browser shows a certificate
warning. Accept the warning for this local tunnel. SSH root login is not
allowed. A reachable setup page is the expected staging end state.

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

The implementation does not perform these actions. The operator performs
this procedure later, during the LAN-side router cutover:

1. Record the source controller version, site list, AP inventory, custom
   ports, controller URL, and backup-retention requirement at cutover.
   Verify its actual address against the `172.16.48.2` reservation. If
   different, use the verified address for source access and rollback.
   The repository does not establish the source runtime version or
   endpoint.
2. Verify source and target backup compatibility before export or
   restore. For controllers `5.13.11.41` and later, require matching
   Major.Minor.Patch. The staged package currently provides
   `5.15.24.19`. If versions differ, do not import or downgrade the
   source. Leave the source active until a supported version-alignment
   operation receives separate approval.
3. Keep the source controller reachable from both the operator and its
   APs during the LAN-side router transition. Move the AP network to the
   new router's LAN before controller migration. If source-to-AP
   management cannot remain available, postpone device migration rather
   than reset APs.
4. Keep the target jail's final production addresses `172.16.0.69` and
   `fd26:a8:6010::69`. Do not use its staging address or the local
   tunnel address as the Inform URL. Verify that source controller and
   APs can reach the target management ports.
5. Export a fresh backup from the source's
   `Global View > Settings > Migration > Controller Migration`. Retain
   the required history. Store the backup securely outside Git. Preserve
   a source snapshot or equivalent full rollback backup.
6. Initialize the target only enough to access its restore function.
   Restore through `Settings > Maintenance > Backup & Restore`. Use an
   application export, not a live copy of MongoDB files. Expect the
   backup to replace temporary target configuration.
7. Return to the source migration wizard and confirm restoration. Enter
   `172.16.0.69` as the target Controller IP/Inform URL. Select the
   managed devices and use `Migrate Devices`. Keep the source online
   until the target shows every migrated device as `Connected`.
8. Verify the site configuration, SSIDs, VLANs, AP inventory, wireless
   client connectivity, and expected controller history. Do not claim
   that staging verified these production checks.
9. If target checks fail, use its
   `Global View > Settings > Migration > Controller Migration` wizard to
   reverse the transfer. Export the target backup and restore it on the
   version-compatible source. Enter the verified source address,
   expected `172.16.48.2`, as the destination and migrate devices back.
   Verify every moved device as `Connected` on the source before
   stopping the target. A source snapshot alone does not reverse AP
   Inform URL changes.
10. After acceptance, finish `Forget Devices` on the source and stop its
    controller service. Retain its backup and stopped server until the
    operator explicitly retires them. Do not run two active controllers
    managing the same devices.
11. Change `omada.int.jseba.dev` only during final retirement. Remove
    the source's `omada` DHCP reservation from
    `router_services_dhcp_static_maps`. Add an exact A record through
    `router_services_dns_static_hosts`: `hostname: omada`,
    `domain: int.jseba.dev`, `rr: A`, `server: 172.16.0.69`. Do not
    apply this future DNS change during staging.

Production router cutover still requires separate approval, as the Scope
section states. Staging does not prove data migration, device migration,
or production Wi-Fi operation.

References:

- TP-Link controller migration and backup compatibility:
  <https://www.tp-link.com/us/document/13126/>
- TP-Link Omada controller ports:
  <https://www.tp-link.com/us/document/13090/>
- FreeBSD port `net-mgmt/omada5`:
  <https://www.freshports.org/net-mgmt/omada5/>

## PXE Network Boot

PXE and TFTP are disabled by default. To enable them, supply an x86_64 UEFI
loader and set `router_services_pxe_enabled: true`. Set
`router_services_pxe_bootfile` to its path relative to
`router_services_pxe_tftp_root` (default `/usr/local/share/tftp`).
The bootfile must be a regular file. The root must be an absolute path other
than `/`. Neither path can contain a `..` component, comma, or newline.

The host path for the loader is
`<router_bastille_root>/jails/dnsmasq/root<tftp-root>/<bootfile>`.
Give the dnsmasq runtime user read permission for the loader and traversal
permission for its parent directories. The role creates the TFTP root as
`root:wheel` with mode `0755`. It does not manage or delete boot assets.
Missing assets stop the play before the dnsmasq configuration is rendered.

For iPXE without an embedded script, set
`router_services_pxe_ipxe_boot_url` to an existing script on an independently
managed HTTP(S) service. The URL cannot contain commas or newlines. With the
default empty URL, iPXE receives no boot filename, which prevents a
chainload loop. The role does not provide a web server or Talos assets.

Clients that report architecture 7 or 9 receive the UEFI loader. Other
architectures and clients without option 93 retain normal DHCP without a
boot filename. The dnsmasq jail address is the next-server address.
Disabling PXE again removes the TFTP listener and boot advertisement after
the configuration restart, but leaves the assets in place.
Use `staging.yml` for the isolated staging deployment. Production cutover
still requires separate approval.

Real UEFI execution and Talos bootstrap require externally supplied assets.
The loader must satisfy the target firmware's security policy.

## Verification and Limits

Observed stage checks, from an isolated Linux client:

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

The actual production configuration is tested on a separate isolated VNET
bridge. This bridge has no physical NICs. It is not the production network.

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
router hop. Public IPv6 Internet access and a full production cutover are
not tested.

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
ssh -i /home/josh/.ssh/ansible@ops.jseba.dev ansible@172.16.254.1 "sudo -n qm guest cmd 4000 network-get-interfaces"
```

The `qm cloudinit dump` command shows the generated v1 seed, not the custom
v2 seed. The actual ISO and guest use the custom v2 seed instead.

The stage does not prove these:

- Tailscale authentication
- Production cutover
- A fully tested production WAN

## Rollback

CAUTION: Rollback erases the staged changes. Stop only VM 4000. The old
router is never touched.

Run rollback commands on the Proxmox host, over SSH with sudo, one per line:

```
sudo -n qm stop 4000
sudo -n qm rollback 4000 pre-ansible
sudo -n qm start 4000
```

The `pre-ansible` snapshot is created manually before the first deployment.
The stage playbook does not create it. An existing stage snapshot already
exists. On a fresh VM, make sure that it exists before you deploy:

```
sudo -n qm listsnapshot 4000
sudo -n qm snapshot 4000 pre-ansible
```

List snapshots first. Create the snapshot only if it is absent.

The `pre-ansible` snapshot is not a tuning rollback. Tuning has a per-key
rollback in the Network Performance Tuning section.
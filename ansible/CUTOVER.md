# Router cutover SOP

## Purpose and authority

Phase 1 is complete. This SOP records that status and retains gates for the pending Omada migration and any later Proxmox host transfer.
The [operations and isolated rebuild runbook](README.md) covers routine convergence.
Creating or updating this SOP does not authorize execution of any remaining phase.

Run each remaining phase as a separate approved change. Start the next phase only after the operator accepts the current phase.
Keep the existing hosts and services available until their dependencies are discovered and phase 2 passes. Host removal/reinstallation ends the immediate rollback path to its VMs.

| Phase | Result | Required gate |
|---|---|---|
| 1 — Router promotion (completed; historical) | FreeBSD serves production; OPNsense is out of service | Preserve operator acceptance; do not rerun the promotion |
| 2 — Omada migration (pending) | The router's Omada jail manages all intended devices | Separately approved window; device and client validation before source retirement |
| 3 — Proxmox host transfer (requires rediscovery/replan) | An independently approved host joins the intended target cluster | Prove no live router/controller dependency; source and target validation |

## Current status

The operator reports that the FreeBSD router has been primary for more than 72 hours with no noticeable client differences. Phase 1 used a no-cable-change evaluation beside OPNsense on the existing infrastructure; OPNsense is now out of service. The router has **not** moved to the new Proxmox cluster. This operator report is not a claim that every historical lab or checklist item below was repeated in production.

Omada service/data/device migration awaits the next maintenance window. This cleanup does not restore a controller backup, adopt or migrate devices, change the source reservation, or shut down the old controller. Phase 3's earlier assumption that the router already ran in the target cluster is invalid: rediscover dependencies and replan before authorizing any host transfer.

## Maintenance record

Keep this record and command output outside Git. Exclude passwords, tokens, private keys, and unredacted service exports.
Record actual values before the relevant phase. Repository values describe intended configuration, not live discovery.

| Record | Required information |
|---|---|
| Change control | Operator, start time, outage notice, each phase's acceptance time, approver |
| Stop limits | Maximum outage, validation deadline, observation interval, rollback decision time for each phase |
| Independent access | Local console or out-of-band access to both hypervisors and the new router |
| Physical map | Old/new WAN and LAN ports, switch ports, VLANs, bridges, cable labels, photographs |
| Production baseline | Current LAN/WAN addresses, routes, DHCP options and active leases, DNS answers, external address, service behavior |
| Recovery copies | Backup locations, checksums, restore verification, VM IDs, VM configuration, autostart state |
| Omada inventory | Actual source endpoint/version, target version, sites, devices, SSIDs, VLANs, portal features, custom ports |
| Source cluster | Cluster name, retiring node name/address, surviving node, votes, QDevice, Ceph, storage and guest dependencies |
| Target cluster | Cluster name, existing member address, join fingerprint, version, management/Corosync/storage networks |
| Reused host | Final hostname, management address/prefix/gateway/DNS, Corosync addresses, NIC/bridge map, selected installation disks |
| Acceptance | Observed result for each validation item, unresolved faults, operator decision, next phase authorization |

1. Schedule each remaining phase's maintenance window with a local operator and independent console access; establish whether any physical changes are actually required.
2. Record the stop limits before the outage starts.
3. Preserve a management path that does not depend on Tailscale, DNS, or the Omada controller.
4. Download required packages, installation media, and recovery instructions before the outage.
5. Store recovery copies outside both the retiring host and its guest storage.
6. Freeze unrelated network, firmware, controller, and cluster changes until each phase passes.
7. If a required input or validation result is missing, stop before the next disruptive action.

CAUTION: Never enable duplicate production gateways, DHCP servers, or router advertisements on the same broadcast domain. OPNsense is out of service; this document does not authorize reactivation.

CAUTION: Do not shut down or retire an existing Proxmox host while it supports the production router, source Omada controller, or any other live dependency. Phase 2 acceptance alone does not prove a host is safe to retire.

## Phase 1 — Router promotion (completed; historical, do not rerun)

### Recorded configuration and evidence limits

The original plan assumed cable transfer to another hypervisor; that was not the executed phase 1 topology. The operator instead deployed beside OPNsense on existing infrastructure without cable changes. Do not replay the former readdressing, temporary host-route, cable-transfer, seed, or promotion steps.

The repository records these production values. They are intended values, not independent evidence of the live network:

| Item | Production value |
|---|---|
| Router LAN | `172.16.0.1/16`, `fd26:a8:6010::1/56` |
| Router interfaces | WAN `vtnet0`, LAN `vtnet1`, LAN bridge `bridge0` |
| DHCPv4 | `172.16.1.1`–`172.16.15.255`, mask `255.255.0.0`, two-hour lease |
| DHCPv4 options | Gateway and DNS `172.16.0.1`, domain `int.jseba.dev` |
| IPv6 | SLAAC LAN prefix `fd26:a8:6010::/64`; address-only DHCPv6 pool `fd26:a8:6010:1::1`–`fd26:a8:6010:1:0:ffff:ffff:ffff`; no downstream prefix delegation |
| dnsmasq | `172.16.0.67`, `fd26:a8:6010::67`, pool-link alias `fd26:a8:6010:1:1::67/64` |
| AdGuard Home | `172.16.0.53`, `fd26:a8:6010::53` |
| Unbound | `172.16.0.54`, `fd26:a8:6010::54` |
| Tailscale | `172.16.0.68`, `fd26:a8:6010::68` |
| Omada | `172.16.0.69`, `fd26:a8:6010::69` |
| Kanidm | `172.16.0.70`, `fd26:a8:6010::70`, backend TCP `8443` |

Inventory identifies VM `4000` on `pve1` at `172.16.228.2`. It does not establish physical port numbers, bridge membership, or new-cluster placement. Record actual VM/host identities, MACs, VLANs, switch ports, bridges, and independent management paths before any future topology change. Discover the source Omada endpoint rather than assuming reserved `172.16.48.2` is its runtime address.

Historical isolated staging used `192.168.0.1`, an opt-in `vmbr2` jump path, and WAN DHCP lease `172.16.1.186`. Those are lab addresses, not current production management. Verify isolation before a rebuild; never connect a staging WAN whose subnet overlaps the intended LAN.

Any future WAN migration must separately establish ISP identity/lease requirements, IPv4 and IPv6 routes, package/resolver access, and rollback. A private lab WAN is not production WAN proof. Any router rollback must reconcile active DHCPv4/DHCPv6 leases and reservations before restoring another server; the migration did not import the source lease database. Preserve the LDAP collision fix at `172.16.48.6` and verify consumers.

The full convergence order is `freebsd_system`, then `router_network`, then bhyve/Bastille and service roles. `router_network` is the connectivity-changing boundary. Before a network migration, retain independent console access and ensure required packages/jail releases are installed and upstream/resolver access works for later network-dependent tasks. Detached activation does not make arbitrary tagged subsets safe. Service-only tags assume system, network, and jail prerequisites already converged.

### Current operations, not promotion

Routine convergence uses the direct production inventory at `172.16.0.1`:

```sh
just ansible-playbook router.yml
```

No cutover-confirmation flag, staging address override, or `-e @staging.yml` is needed. This is not authorization to rerun a transition. Use the [isolated rebuild instructions](README.md#isolated-rebuild-only) only for a verified isolated target.

Do not run `bootstrap.yml` for routine production convergence or after a hypervisor reboot. Its firstboot seed deliberately remains `router-staging` at `192.168.0.1/24` for isolated rebuild safety. Do not rearm `/firstboot` on production. A runtime staging alias loss is not a reason to refresh the seed.

### Validation reference (not a record of executed production checks)

Retain these checks for a separately approved validation window or future change plan. They do not authorize a reboot, lease renewal, or topology change, and are not evidence that the operator's phase 1 observation exercised every item. Record command results, timestamps, and the client used. Router-console inspection commands:

```sh
ifconfig vtnet0
ifconfig vtnet1
ifconfig bridge0
netstat -rn -f inet
netstat -rn -f inet6
service pf status
pfctl -s nat
pfctl -s rules
bastille list
cat /var/db/freebsd_router/activation.status
```

Expect the production LAN addresses on `bridge0` and the LAN member on that bridge. Expect an ISP WAN lease and default route on `vtnet0`. Expect PF enabled, LAN-to-WAN NAT rules, and a completed activation. Verify Tailscale return routes via its jail. After the approved router change, verify that the retired `10.0.0.0/8` route via `172.16.255.1` is absent from the IPv4 routing table and `route_lan2` is absent from `/etc/rc.conf`. Verify enabled jails are running at their production addresses. Inspect service status inside each enabled jail, for example:

```sh
bastille cmd dnsmasq service dnsmasq status
bastille cmd unbound service unbound status
bastille cmd adguard service adguardhome status
bastille cmd tailscale service tailscaled status
bastille cmd tailscale tailscale status
```

From a production client, renew a lease only after the lease-collision gate is satisfied. Record the DHCP server, address, mask, gateway and DNS. Expect server `172.16.0.67`, an unused pool address, mask `/16`, gateway and DNS `172.16.0.1`, and domain `int.jseba.dev`. Verify a reserved client receives its configured address. Verify an active dynamic client name and PTR resolve after its lease registers. Verify no other DHCP server answers.

From a dual-stack client, inspect the IPv6 address, default route, and DNS. Expect SLAAC in `fd26:a8:6010::/64`, or an address from the stateful pool when the client requests DHCPv6. The RA default next hop is the dnsmasq jail link-local address, not necessarily `fd26:a8:6010::1`. Verify IPv6 forwarding through the jail and router. Verify the gateway DNS address `fd26:a8:6010::1` where the client accepts RDNSS or DHCPv6 DNS.

Query the gateway over UDP and TCP for `vm1.int.jseba.dev`; expect `172.16.228.1`. Query an external name and expect a public answer. Query a known filtered name and compare the result with the approved AdGuard policy. Repeat DNS over IPv6. The intended path is gateway port 53 redirect to AdGuard, local zones to dnsmasq, and public recursion through Unbound. Verify an ordinary LAN client can reach an external IPv4 service through NAT. Verify the required IPv6 Internet path separately. If Plex remote access is required, verify TCP `32400` from an external client reaches `172.16.48.1`.

From a LAN client, verify the existing `idp.jseba.dev` and wildcard authentication records resolve as expected. If Kanidm is enabled, query `sso.jseba-auth.dev` for both jail addresses and open `https://sso.jseba-auth.dev/` from the LAN. Expect a valid certificate and the intended service. Port 443 redirects to the jail backend on 8443; this is not a WAN exposure. Verify login with an authorized test account without recording credentials.

Verify the target Tailscale node is authenticated and its approved `172.16.0.0/12` and exit-node advertisements match the maintenance decision. From an authorized tailnet client, reach a LAN service and exercise the exit node if enabled. Verify return traffic works and the source does not advertise conflicting routes. Verify APs still reach the source Omada controller and remain connected. Do not judge the new controller migration in this phase.

Reboot persistence is a useful acceptance gate for a future approved outage, not an instruction to reboot now. Require console access, verified backups, a persistent management path, and assurance that the seed cannot reapply staging. Repeat bridge, WAN, PF, jail, DHCP, DNS, routing, and Tailscale checks after any approved router reboot. Do not reboot the hypervisor or rerun bootstrap as a shortcut.

### Historical acceptance and future recovery

The operator's completed phase 1 observation is recorded above. Preserve detailed acceptance evidence and exceptions in the external maintenance record; do not manufacture command results from the observation report.

Stop any future change on duplicate gateway/DHCP responses, unresolved lease collisions, failed network activation, loss of console access, failed required WAN/service behavior, or loss of source Omada connectivity. Recovery requires a fresh plan for the actual no-cable-change topology, not the superseded cable-transfer rollback. Isolate conflicting router advertisements/services and reconcile leases before restoring an old server. Do not power off or rebuild a host as a router rollback.

Phase 2 still requires separate approval, a current baseline, and the gates below.

## Phase 2 — Omada controller migration

### Entry gate and inventory

Phase 1 is complete, but migration remains pending and requires its own approved window. Establish a current production-router/client baseline using the validation reference above and record any unresolved checks or exceptions. The source controller and every managed device must remain reachable. Keep independent management access; do not infer migration acceptance from routine router convergence.

Record these items in the maintenance record before migration:

- The source VM identity, host, access method, actual IP address, controller URL, and listening ports. The repository reserves `172.16.48.2`, but does not establish the runtime address. Compare the source VM network configuration, DHCP lease, DNS answer, and controller UI. Use the actual reachable address for source access and recovery.
- The source and target controller versions from their UIs, including all version components. The staging observation was FreeBSD package `omada5-5.15.24.19_3`, not a production version claim.
- All sites and their device identities, models, IP addresses, VLANs, and current connection states. Include APs and every other managed device. Record the required device selection and expected device count for each site.
- The SSIDs, VLANs, portal dependencies, custom ports, canonical controller host or Inform override, device management credentials, and required history retention. Record whether cloud access or account binding already exists.
- The operator access method, backup location, recovery owner, observation window, and a tested method to restore the source VM. Keep credentials and backups outside Git.
- The supported authenticated, non-reset procedure to repoint Inform for each device model and firmware. Verify working device credentials and access before migration. Record the procedure and its source without recording credentials in Git. If a device lacks a proven recovery path, stop before moving any devices.

Open the target at `https://172.16.0.69:8043/` from the production LAN or through the independent management path. The target IPv6 address is `fd26:a8:6010::69`. The default certificate is self-signed. Authenticate the endpoint through the independent management path before accepting its certificate. Do not use the staging address or a local SSH tunnel address as the device Inform endpoint.

For controllers at or after `5.13.11.41`, the source and target must have the same Major.Minor.Patch version. If the versions do not match, stop before export or restore. Do not downgrade the source. Obtain separate approval for a supported version-alignment procedure. Also stop if backup compatibility, site coverage, device reachability, or the source recovery method is uncertain.

The target uses the native FreeBSD `omada5` package. PDF export is a known unsupported feature. AP management compatibility and other native-platform limits are not established by staging. Compare required features with the source inventory. If a required feature cannot be demonstrated on the target, stop the migration.

The staged package's `service omada stop` waited more than ten minutes after the controller logged its exit. A test-only forced termination recovered fresh staging data. This does not establish a safe production stop. Before data migration, secure an application backup and rehearse graceful stop and recovery on nonproduction data. Record a tested VM backup and recovery path. Do not assume that a jail or VM power cycle safely stops MongoDB or preserves controller data. Do not force-kill a production process as the default recovery.

### Restore the application backup

1. Verify operator access to both controllers. Verify that devices can reach both controllers. Verify the recorded custom ports and firewall policy. Default LAN ports are TCP `8043`, `8088`, `8843`, and `29811`–`29816`, plus UDP `29810` and `27001`. Do not expose the MongoDB port or controller management to the WAN.
2. Resolve custom-port and canonical-host differences before migration. Verify the actual target listener and the Inform host that the controller advertises. If the wizard, restored configuration, or canonical host directs devices elsewhere, stop. Resolve the conflict before selecting devices. DNS retirement later in this phase does not substitute for a reachable Inform endpoint.
3. Create a fresh source application backup in `Global View > Settings > Migration > Controller Migration`. Include the required history. Store the backup securely outside Git. Record its location, version, and restore credentials. Retain a separate recoverable source VM backup or snapshot.
4. Initialize the target only enough to access its restore function. Open `Settings > Maintenance > Backup & Restore`. Restore the application backup. The restore replaces temporary target configuration. Never copy live MongoDB files.
5. Sign in to the restored target. Compare sites, SSIDs, VLANs, portal configuration, inventory, required history, custom ports, and canonical host with the source record. Verify that `172.16.0.69` and the actual management ports remain reachable. If the restore or a required native feature fails, stop.

### Transfer devices and validate

1. Return to the source controller migration wizard. Verify that the target restore completed. Enter `172.16.0.69` as the target Controller IP or Inform host. Use the form required by the wizard. Do not enter a tunnel address. If the wizard requires a port or URL, use the verified target listener and vendor-supported format. If the effective Inform endpoint remains ambiguous, stop.
2. Select the recorded sites and managed devices. Start `Migrate Devices`. Keep the source online and reachable throughout the transfer. Do not select `Forget Devices` yet.
3. Compare the target inventory with the recorded list. Every selected device must show `Connected` on the target. If a device is missing, disconnected, or points to the wrong endpoint, stop. Use the recovery procedure. Do not factory-reset a device.
4. Compare site configuration, SSIDs, VLANs, portal configuration, and required history with the source record. Test representative clients on each required Wi-Fi and VLAN path. Verify association, the expected address and gateway, DNS resolution, and access to the expected local and external services. If a portal exists, complete its normal client authentication flow. Record results for the observation window.
5. If cloud access or account binding existed on the source, use the existing account and vendor procedure. Transfer or restore that access or binding. Verify access and the intended binding. Do not create or bind a cloud account merely for this migration.

If a required feature, device, client path, or observation fails, stop. Record the failure and recover before further retirement. The target must show every selected device as `Connected`. A successful Wi-Fi client test alone does not prove controller management.

### Recovery before source retirement

If the target UI works but acceptance fails, use `Global View > Settings > Migration > Controller Migration` on the target. Export a fresh target application backup with the required history. Restore it on the version-compatible source. Use the recorded, reachable source IP and actual management ports as the reverse destination. Select all moved devices and migrate them back. Verify that every moved device shows `Connected` on the source before stopping the target. Verify the client paths again. Keep the source as the sole active manager of those devices.

If the target UI is unavailable, first preserve the current state and the source backup. Inspect the target service and MongoDB status and logs through the independent router console. Restore target UI access using the rehearsed graceful recovery path. Then use reverse migration. A service stop is not a jail or VM power cycle. A forced restart can damage controller or MongoDB data. Stop and assess data integrity before any power cycle. If required, use the tested backup recovery path.

If target UI recovery is not possible, restore the compatible source controller from its application backup or tested VM backup. Make its recorded endpoint reachable to the devices. For each moved device, use its supported, authenticated device-management method to direct it to the source controller. Use the recorded device credentials and the vendor procedure for that model and firmware. Verify every device as `Connected` on the source. If a device has no supported non-reset path, stop and obtain vendor recovery guidance. Do not factory-reset it. A source VM snapshot alone does not reverse a device's changed Inform endpoint.

### Accept migration and retire source service

1. Obtain the operator's migration acceptance after all device and client tests pass for the recorded observation window. Record the evidence and approval. This approval permits source service retirement, not Phase 3.
2. Complete `Forget Devices` on the source only after the target shows every moved device as `Connected`. Stop the old controller service by its documented graceful method. Verify that it no longer manages devices. Retain the source VM and its recoverable backup until Phase 3. Before removing the reservation, establish and record a stable, nonconflicting source recovery address and management path. If the source depends on that reservation, arrange another address before proceeding.
3. In `ansible/host_vars/router.yml`, remove the `omada` entry from `router_services_dhcp_static_maps`. Add this exact entry to `router_services_dns_static_hosts`:

   ```yaml
   - hostname: omada
     domain: int.jseba.dev
     rr: A
     server: 172.16.0.69
   ```

   Apply both changes together using `just ansible-playbook router.yml` with the direct production inventory. Service-only tags require already-converged system, network, and jail prerequisites. Do not use the staging override. Removing the reservation also removes its generated static DNS record. These changes are Phase 2 retirement work only, not part of this cleanup.
4. Query `omada.int.jseba.dev` through the production client DNS path after caches expire or are cleared. The A answer must be `172.16.0.69`, not the source address. Open the target UI by that name and verify device connectivity again. If DNS, the UI, or device connectivity fails, stop retirement. Restore the recorded DNS and reservation configuration through the same Ansible path as appropriate. Do not proceed to Phase 3 until the fault is resolved.
5. Record the final device count, client and DNS results, observation window, source service state, and backup location. Obtain signed Phase 2 acceptance before Phase 3.

References: [TP-Link controller migration](https://www.tp-link.com/us/document/13126/), [Omada ports](https://www.tp-link.com/us/document/13090/), and [FreeBSD omada5 port](https://www.freshports.org/net-mgmt/omada5/).

## Phase 3 — Transfer the old Proxmox host

### Entry gate and maintenance record

Do not start until phases 1 and 2 have recorded acceptance and their observation windows have passed. **Rediscovery and replan are required before authorizing this phase:** the router remains on existing infrastructure, not the new target cluster. Inventory identifies VM `4000` on `pve1` at `172.16.228.2`; verify live placement, cluster membership, and the source Omada host. If the proposed retiring host supports the router or another live dependency, stop: the procedure below cannot be executed unchanged. Any prerequisite workload relocation requires its own approved plan. Keep the production router and accepted Omada service in operation; do not stop, move, reboot, or alter their VM or host under this phase.

Record these values in the maintenance record before changes:

- The source cluster name, all node names and addresses, and the retiring node's physical identity and serial number.
- A surviving source node and independent console access to each affected host.
- The target cluster name, all node names, addresses, versions, and an existing target member's API address and certificate fingerprint.
- The final unique hostname, management IP and prefix, gateway, DNS, time source, VLANs, bridge mappings, and Corosync link addresses for the reinstalled node.
- Every source guest ID, name, owner, disks, storage, network, boot order, startup policy, and disposition.
- All local and shared storage, mount points, disk serial numbers, backup locations, and dependencies on the retiring node.
- Source and target HA, replication, Ceph, QDevice, quorum, firewall, and network dependencies.
- An approved source quorum and QDevice topology change, including votes before and after each step and recovery for lost quorum.
- The approved installation disk serial numbers and the noninstallation disks and data to preserve.
- Backup identifiers, off-host locations, restore-test results, approval, and the maintenance window.

On each cluster, record `pvecm status`, `pvecm nodes`, and `pveversion -v`. Inventory guests and storage with the Proxmox interface and the relevant node configuration. Compare the physical host serial number with the maintenance record. Record unknown values instead of assuming the source identity or guest IDs.

Verify both clusters are quorate and healthy. Record every source member and vote before selecting the surviving node that runs removal commands. Follow the [Proxmox cluster manager guide](https://pve.proxmox.com/pve-docs/chapter-pvecm.html) for the installed version. The guide requires QDevice removal before node removal. Include that step in the approved quorum plan when a QDevice exists. Calculate quorum after QDevice removal and after the retiring host stops.

For a two-node source, approve the controlled transition to one node before power-off. Without a QDevice, the lone survivor normally loses quorum until membership changes. Record how surviving HA resources behave during this gap. Resolve watchdog and fencing risks before power-off. Use the narrowly scoped exception in step 4 only after physical fencing. For other topologies, require quorum throughout removal or stop for a separate topology plan. Never reduce votes to bypass an unexplained partition.

### Archive and remove source dependencies

Back up every old guest and the retiring host's local data and configuration to retained off-host storage. Include guest configuration, storage mappings, network configuration, and relevant cluster configuration. Protect backups that contain secrets. Restore representative guests and host data in an isolated environment. Record successful restore results and verify the backups remain accessible after the host is off.

Evacuate guests that must remain active to approved source-cluster hosts. Shut down retired guests and archive them. Remove all replication jobs involving the retiring node, including jobs whose direction changed after migration. Remove or update HA resources and rules that depend on the retiring node. Verify that no active guest or service depends on it.

If Ceph uses the retiring node, use the approved Ceph procedure before cluster removal. Verify sufficient capacity, healthy data placement, pool `size` and `min_size`, and remaining monitor, manager, and CephFS metadata services. Remove its Ceph roles in the approved order. Wait for healthy rebalancing after each OSD removal. If capacity, quorum, or health is insufficient, stop.

### Remove the source node

CAUTION: Removal changes cluster membership. Reinstallation erases the selected installation disks. If the host identity, backup, disk selection, or source quorum is uncertain, stop.

1. Apply the approved QDevice and quorum plan while the source cluster is quorate. If a QDevice exists, remove it under that plan. Before power-off, verify the remaining votes match the recorded normal path or approved two-node exception. If neither path is safe, stop.
2. Power off the retiring host after all dependencies are removed.
3. Fence it from the source cluster network and prevent an automatic restart with its old configuration.
4. On the recorded surviving **source** node, verify the cluster name and membership with `pvecm status` and `pvecm nodes`. For the normal path, require quorum before step 5.

   **Two-node exception:** Require prior approval, exactly two original source members, and exactly one remaining member. Require one vote per node and no remaining QDevice. Verify the retiring host is physically off and fenced against restart. Verify no unaccounted node or partition remains. If these conditions fail, stop without changing votes.

   If the approved survivor lacks quorum, run this command on that survivor only:

   ```sh
   pvecm expected 1
   ```

   Then immediately complete step 5 to remove the fenced member. Never run this command on the target cluster. The [pvecm manual](https://pve.proxmox.com/pve-docs/pvecm.1.html) documents this expected-vote workaround.
5. On that same source node, set `RETIRING_SOURCE_NODE` to the retiring node name from the maintenance record. Then run:

   ```sh
   : "${RETIRING_SOURCE_NODE:?Set from maintenance record}"
   pvecm delnode "$RETIRING_SOURCE_NODE"
   pvecm nodes
   pvecm status
   ```

6. Verify that the retired node is absent and the source cluster is quorate. For the two-node exception, require one configured member and the expected single-node vote count. Do not leave temporary vote reduction as a substitute for removing the retired member. If results differ, stop and use the approved quorum recovery plan. Do not make further vote changes.
7. Review the backed-up residual configuration before cleanup. Remove only obsolete configuration under `/etc/pve/nodes/<retiring-source-node>`. Remove only the retired host's no-longer-needed public key or fingerprints. Review source HA rules for residual references. Do not remove unrelated entries or manually delete live Corosync files.

### Reinstall and prepare the target join

The removal and reinstall boundary is irreversible without recovery from backup. Do not boot the old installation on the source network after removal. Do not blindly rejoin the source cluster.

1. Keep the host isolated from both cluster networks during installation. Retain independent console access.
2. Select the approved Proxmox installer version compatible with the existing target cluster. Record the actual versions. Stop if compatibility is uncertain.
3. Match each installation disk to the approved serial number before you erase it. Do not select or import noninstallation data disks. If their safety is uncertain, disconnect them.
4. Install Proxmox cleanly. Configure the recorded final unique hostname, IP, gateway, DNS, time source, VLANs, and bridges.
5. Configure the recorded Corosync links separately from management and storage as required by the target topology. Match VLANs, MTU, reachability, and latency to the target. Do not expose old shared guest storage to both clusters.
6. Reboot the reinstalled host. Verify its identity, time synchronization, network configuration, and console access after reboot.
7. Verify that the new installation has no guests and no active connection to old shared guest storage. Joining overwrites `/etc/pve` and inherits the target storage configuration. Do not restore old `/etc/pve` wholesale.
8. Inspect the target storage configuration and node restrictions before joining. Plan any required node restrictions and local storage mapping so the new node cannot access unavailable or source-cluster guest storage.
9. Verify the target member's identity, cluster membership, version compatibility, and SHA-256 API certificate fingerprint through a trusted independent channel. Do not infer target membership from the router's `pve1` inventory entry.
10. Verify firewall and routing allow SSH TCP 22 and Corosync UDP 5405–5412 between cluster nodes. Verify TCP 8006 API access to the selected member. Verify connectivity on all configured Corosync links. Use the target's approved firewall policy.

### Join the existing target cluster

1. Connect the prepared host to the approved target networks.
2. On the **reinstalled host**, set `TARGET_MEMBER_IP` to the existing target member's IP from the maintenance record.
3. Choose exactly one join command. Do not run both variants.
4. If Link 0 uses the default address, run:

   ```sh
   : "${TARGET_MEMBER_IP:?Set from maintenance record}"
   pvecm add "$TARGET_MEMBER_IP"
   ```

5. If Link 0 uses a separate Corosync network, set `LOCAL_LINK0_IP` to this reinstalled host's local Link 0 IP. Then run:

   ```sh
   : "${TARGET_MEMBER_IP:?Set from maintenance record}"
   : "${LOCAL_LINK0_IP:?Set local Link 0 from maintenance record}"
   pvecm add "$TARGET_MEMBER_IP" --link0 "$LOCAL_LINK0_IP"
   ```

6. If the target topology requires additional links, include its approved link parameters in the selected command.
7. Compare the displayed SHA-256 API fingerprint with the independently recorded fingerprint before accepting it.
8. Enter the target member's requested `root@pam` credential without recording it.
9. If the fingerprint differs or the join fails, stop and investigate. Do not force the join.

### Validation and recovery

On both clusters, run `pvecm status` and `pvecm nodes`. Verify the source is quorate without the retired node. Verify the target is quorate and lists the reinstalled node and its existing members. Verify the new node reports the intended target cluster. Review target storage availability and node restrictions before enabling access. Do not automatically restore or start retired guests. Restore an archived guest only under a separate approved plan with a unique guest ID and safe storage isolation.

Verify that the router VM remains running on its independently recorded production host, which is not assumed to be a target-cluster member. From a LAN client, under the approved validation plan, renew a DHCP lease and verify the expected gateway and DNS. Resolve an internal name and an external name. Verify Internet access and expected ad filtering. Verify Omada devices remain connected to the accepted target controller. Record results and the observation window.

If any validation fails, stop. Preserve evidence and retain the backups. Before source removal, restore service through the approved source recovery plan. After removal or reinstall, recover required guests and host data from tested backups onto an approved isolated host. Do not boot the old cluster configuration or blindly rejoin the source. Escalate quorum, storage, or identity errors before further changes.

Record the operator, approver, start and end times, and observation window. Record cluster status, client results, exceptions, and signed phase acceptance in the maintenance record.

## Configuration sources

- [Shared production topology](group_vars/routers.yml)
- [Production service values and reservations](host_vars/router.yml)
- [Staging overrides](staging.yml)
- [Management inventory](inventory.yml)
- [Router prerequisites and validations](router.yml)
- [Network activation tasks](roles/router_network/tasks/main.yml)
- [Detached network activation](roles/router_network/templates/apply-network.sh.j2)
- [Bastille address configuration](roles/bastille/tasks/configure.yml)

These sources establish intended configuration. The maintenance record establishes live values and acceptance evidence.

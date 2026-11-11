# Router cutover SOP

## Purpose and authority

This SOP promotes the FreeBSD staging router, migrates Omada, and transfers the retired Proxmox host to the target cluster.
The [staging runbook](README.md) covers deployment details. This SOP covers the production transition.
Creating this SOP does not authorize its execution.

Run each phase as a separate change. Start the next phase only after the operator accepts the current phase.
Keep the old Proxmox host available until phase 2 passes. Phase 3 ends the immediate rollback path to its VMs.

| Phase | Result | Required gate |
|---|---|---|
| 1 — Router promotion | The FreeBSD router serves the production LAN and WAN | Client validation passes before Omada migration |
| 2 — Omada migration | The new router's Omada jail manages all intended devices | Device and client validation passes before host retirement |
| 3 — Proxmox host transfer | The retired host joins the FreeBSD router's cluster | Source removal and target membership both pass validation |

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

1. Schedule the maintenance window with a local operator available for cable changes.
2. Record the stop limits before the outage starts.
3. Preserve a management path that does not depend on Tailscale, DNS, or the Omada controller.
4. Download required packages, installation media, and recovery instructions before the outage.
5. Store recovery copies outside both the retiring host and its guest storage.
6. Freeze unrelated network, firmware, controller, and cluster changes until each phase passes.
7. If a required input or validation result is missing, stop before the next disruptive action.

CAUTION: Never connect both routers' production LAN interfaces to the same broadcast domain.
Duplicate gateway addresses or DHCP replies can disconnect clients and hypervisors.

CAUTION: Never shut down the old Proxmox host during phases 1 or 2.
Its Omada VM and other dependencies must remain available until migration passes.

## Phase 1 — Cut over the router

### Entry gate and recorded topology

Approve the outage and retain independent console access to both Proxmox hosts and both routers. Do not depend on the router or an Omada-managed switch for console access. Record the operators, start time, rollback deadline, and observation window in the maintenance record. Keep the source Omada controller and its AP network available throughout this phase.

The repository records these production values. They are intended values, not evidence of the live network:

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

Record the actual VM IDs, host names, VM NIC MAC addresses, and Proxmox bridge membership. Record VLANs, physical switch ports, and cable labels. Trace `vtnet0` to the target WAN port and `vtnet1` to the target LAN port. The repository does not establish the physical port numbers. Record both source router cables and their original ports for rollback. Record the current source Omada endpoint and AP reachability rather than assuming that the reserved `172.16.48.2` is its active endpoint.

The inventory describes `vmbr3` as the isolated staging LAN and `192.168.0.1` as the staging router address. Verify its live bridge members and isolation before using it. The recorded staging WAN address `172.16.1.186` is a DHCP lease, not a production management address. It overlaps the production LAN. Disconnect the staging WAN from the old production LAN before changing the router LAN address. Do not connect a temporary WAN whose subnet overlaps `172.16.0.0/16` or `fd26:a8:6010::/56`.

Record the source WAN MAC, DHCP client identity, ISP lease, IPv6 mode, prefix and any ISP authorization requirements. Record the target WAN MAC and client identity. Verify with the ISP or an approved maintenance procedure that the target can obtain service. The target requests WAN DHCPv4 and IPv6 RA/DHCPv6, including a prefix-delegation request. It does not delegate that prefix downstream. Record the expected IPv6 outcome and an explicit decision if the ISP does not provide it. Production PF blocks private and bogon WAN sources and closes WAN SSH. A private test WAN does not prove the production WAN path.

Before the outage, inventory current DHCPv4 and DHCPv6 leases, static addresses and reservations. The target dnsmasq lease database does not import the source database. Reconcile every active or unexpired source lease against target allocation, including sleeping clients. Release or quarantine clients that cannot safely renew, or wait for their actual leases to expire while preventing their return. Do not rely only on the configured two-hour default. Reserve or exclude occupied addresses before service resumes. Apply the same reconciliation in reverse before rollback. Compare all 29 reservations with the live network. The target assigns `ldap` to `172.16.48.6`; the source export collided with `access` at `172.16.48.5`. Verify the LDAP host and its consumers use the intended address before cutover.

Record target service enablement, Tailscale authentication and route approvals, and Kanidm certificate and secret prerequisites if enabled. Verify the source Tailscale router will stop advertising before the target advertises production routes. Before disconnecting staging WAN, verify `dhcpcd`, Bastille, and the jail release are present. Verify all packages required by the network and Bastille roles are present. A full production convergence can require Internet access and credentials, including certificate issuance. Do not assume an isolated stage can download them.

### Readdress the isolated target

CAUTION: Never connect both production gateways, DHCP servers, or IPv6 router advertisements to the same LAN. Keep the old router on the separate production LAN while the target is isolated. Keep the target WAN disconnected from that LAN.

1. Verify the target VM console works and `vmbr3` has no physical or virtual path to the production LAN. Record its current bridge members and addresses.
2. Verify the target WAN is disconnected from the overlapping staging upstream. Verify the source gateway and source Omada remain reachable on the separate production LAN.

   Physical disconnection does not clear a lease or a connected route. On the target VM console, record the current WAN addresses, DHCP client state, and routes:

   ```sh
   ifconfig vtnet0
   service dhclient status vtnet0
   service dhcpcd status
   netstat -rn -f inet
   netstat -rn -f inet6
   ```

   Stop the WAN DHCP clients before removing their addresses. Run the commands as root on the VM console. If a service is already stopped, record that state:

   ```sh
   service dhclient forcestop vtnet0
   service dhcpcd stop
   ```

   Record and remove each staging non-link-local address from `vtnet0`. Use the exact address reported by `ifconfig`, not the example lease in inventory:

   ```sh
   ifconfig vtnet0 inet <recorded-staging-ipv4> -alias
   ifconfig vtnet0 inet6 <recorded-staging-ipv6> -alias
   ```

   Omit the IPv6 command if no non-link-local IPv6 address exists. Retain the link-local address. Removing an address normally removes its connected route. Inspect the routing tables again. For each remaining staging WAN route, identify its destination and gateway before removal. Do not remove LAN or management routes. For example, remove only a recorded staging WAN default route:

   ```sh
   route -n delete -inet default
   route -n delete -inet6 default
   ```

   Run only the command for the address family with a remaining staging WAN default. For another recorded staging WAN network route, use `route -n delete -inet -net <recorded-network/prefix>` or the `-inet6` equivalent. Verify that no staging WAN address or route overlaps either production LAN prefix.

   The base DHCP client can reuse unexpired leases from its lease file. If `/var/db/dhclient.leases.vtnet0` exists, preserve it outside the active filename before starting DHCP on the ISP network:

   ```sh
   test ! -e /var/db/dhclient.leases.vtnet0.staging-cutover &&
     mv /var/db/dhclient.leases.vtnet0 /var/db/dhclient.leases.vtnet0.staging-cutover
   ```

   Stop if the backup filename already exists. Do not delete the preserved lease file. The network role can start the IPv6 client again while WAN is disconnected. Verify that no staging WAN addresses or overlapping routes return before cable transfer.
3. On the target Proxmox host, choose an unused production LAN address for temporary management. The following commands use `172.16.0.254`; first verify it is unused on both networks and absent from existing host configuration. Verify no existing host route for `172.16.0.1/32` will be replaced. Stop if these conditions are not true.
4. From the target Proxmox host, add the runtime-only management address and a host route. Do not add a second `172.16.0.0/16` connected route to `vmbr3`:

   ```sh
   sudo ip address add 172.16.0.254/32 dev vmbr3
   sudo ip route add 172.16.0.1/32 dev vmbr3 src 172.16.0.254
   ```

   These commands assume the recorded isolated bridge is `vmbr3`. Use the recorded bridge instead if it differs. The `/32` route selects the target gateway only. The address and route are not persistent. Keep independent console access.

5. From the repository root, start only the network role through the existing staging jump path:

   ```sh
   just ansible-playbook router.yml --tags router_network -e router_cutover_confirmed=true
   ```

   Do not pass `-e @staging.yml` or other staging overrides. Production is the host variable default. The confirmation variable is required. The role installs the managed network and PF configuration, then starts a detached activation. That script removes the staging bridge address. The in-band sentinel and reconnect tasks run afterward, so this first Ansible command can lose SSH or fail before it finishes. Detached activation does not make the SSH session survive.

6. On the VM console, inspect `/var/db/freebsd_router/activation.status` and `/var/log/freebsd_router-network.log`. Wait for `done rc=0`. If the status says `failed`, or remains incomplete, stop and resolve the reported step through the console.
7. From the target Proxmox host, connect to `172.16.0.1` through the isolated bridge. Verify `bridge0` owns the production addresses and `vtnet1` has no stale staging address. If SSH fails, use the console to diagnose. Do not fall back to the old private WAN lease.
8. From the repository root, rerun the network role against the new address:

   ```sh
   just ansible-playbook router.yml --tags router_network -e router_cutover_confirmed=true -e router_staging_addr=172.16.0.1
   ```

   This override changes the existing jump destination, not the router LAN configuration. Require a successful play and `done rc=0`. Stop if the target cannot reconnect or PF activation fails.

9. Inspect the VM console for stale `192.168.0.1` on `vtnet1` or `bridge0` and remove the cause before connecting production. The network role removes managed cloud network fragments, but unrelated aliases on `vtnet1` can remain. Review `/etc/rc.conf`, `/etc/rc.conf.d/network`, `/etc/rc.conf.d/routing`, and firstboot/nuageinit state. Do not rearm `/firstboot` or consume the old staging seed.

10. While both target interfaces remain isolated, converge the Bastille jail network addresses:

   ```sh
   just ansible-playbook router.yml --tags bastille -e router_cutover_confirmed=true -e router_staging_addr=172.16.0.1
   ```

   Verify the play succeeds. Inspect `bastille list` and each enabled jail's `vnet0` and default routes from the VM console. Verify production jail addresses and the dnsmasq pool-link alias match the table. Stop if a jail fails to start or a required package or jail release is absent. The service roles have not yet changed their listeners and configuration. The LAN outage continues until full convergence succeeds after cable transfer. Do not use this isolated step to activate production Tailscale advertisements.

Do not run `bootstrap.yml` during cutover. It can refresh the staging seed and VM NIC settings and restore the staging bridge alias. The old seed remains a risk if firstboot is rearmed. Arrange a permanent, independently reachable management path after cutover. The temporary `/32` route is not a substitute for persistent management.

### Transfer the cables and converge services

1. Stop or disconnect the old router WAN and LAN. Keep its VM stopped and disable its automatic start. Record the VM ID, host, stop state, and previous autostart setting. Do not shut down the whole source Proxmox host or the Omada controller.
2. Verify that the old gateway, DHCP server, and IPv6 router advertisements cannot reach the production LAN. Verify that the source Omada controller remains reachable on that LAN.
3. Move the labeled production WAN cable to the recorded target WAN port. Move the labeled production LAN cable to the recorded target LAN port. Preserve the independent console path. Verify the Proxmox bridge and VLAN mapping matches the recorded topology.
4. From the target VM console, start the WAN DHCP clients after connecting the ISP cable:

   ```sh
   service dhclient forcestart vtnet0
   service dhcpcd restart
   ```

   The first command obtains WAN DHCPv4. The second restarts the configured IPv6 RA/DHCPv6 client. Verify the ISP lease and default route. Resolve ISP MAC or DHCP identity restrictions before proceeding. Verify the required IPv6 WAN address, route and ISP behavior. Do not treat a prefix-delegation response as downstream delegation.

   Verify Internet access and the host bootstrap resolver before the full play. The `freebsd_system` role runs before the DNS jails converge. It writes `/etc/resolv.conf` and `/etc/resolv.conf.bootstrap` with the configured public bootstrap resolvers. Its DHCP exit hook restores that resolver after lease events. From the console, inspect those files and query a public name. If resolution or package access fails, diagnose WAN routes, PF, resolver reachability and ISP service before continuing. Do not depend on the not-yet-converged jail DNS.
5. Verify the source Tailscale advertisements are withdrawn and approve target production routes and exit-node behavior. The full production play can advertise them as soon as its Tailscale role runs. Do not run the play while the source still advertises conflicting routes. From the repository root, run the full production play through the proven target jump path:

   ```sh
   just ansible-playbook router.yml -e router_cutover_confirmed=true -e router_staging_addr=172.16.0.1
   ```

   Do not pass staging extra-vars. This run applies production service configuration after the network and Bastille roles. Supply existing authorized secrets by the repository's normal secure method. Stop on any failed or stalled task. Do not record credentials in the maintenance record.

   A staged Omada graceful stop previously waited more than ten minutes. If Omada blocks convergence, stop and investigate. Do not force-kill it or power-cycle its jail or VM as a presumed safe recovery.
   After convergence, open `https://172.16.0.69:8043/` from the LAN. Expect the fresh target setup page. Do not import production controller data or adopt APs in this phase.
6. Verify the full play succeeded. Keep the source Omada controller active. Do not migrate APs in this phase. Record the target production management path. Before removing the temporary `/32` address and route, prove the replacement path from an independent session. Then remove only the temporary entries added in this procedure, not existing host routes or addresses.

   Verify the approved permanent management route is configured to survive a target Proxmox host reboot. Preserve independent console access while changing host networking. Do not reboot the Proxmox host for this check.

### Validate the router and clients

Record command results, timestamps and the client used. On the router console, run:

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

Expect the production LAN addresses on `bridge0` and the LAN member on that bridge. Expect an ISP WAN lease and default route on `vtnet0`. Expect PF enabled, LAN-to-WAN NAT rules, and a completed activation. Verify the configured `10.0.0.0/8` route via `172.16.255.1` and Tailscale return routes via its jail. Verify enabled jails are running at their production addresses. Inspect service status inside each enabled jail, for example:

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

Verify `10.0.0.0/8` destinations and the existing authentication route work from a LAN client. Verify the existing `idp.jseba.dev` and wildcard authentication records resolve as expected. If Kanidm is enabled, query `sso.jseba-auth.dev` for both jail addresses and open `https://sso.jseba-auth.dev/` from the LAN. Expect a valid certificate and the intended service. Port 443 redirects to the jail backend on 8443; this is not a WAN exposure. Verify login with an authorized test account without recording credentials.

Verify the target Tailscale node is authenticated and its approved `172.16.0.0/12` and exit-node advertisements match the maintenance decision. From an authorized tailnet client, reach a LAN service and exercise the exit node if enabled. Verify return traffic works and the source does not advertise conflicting routes. Verify APs still reach the source Omada controller and remain connected. Do not judge the new controller migration in this phase.

Schedule a production reboot inside the approved outage, with console access and the old router still isolated. Before reboot, verify the seed cannot reapply staging and that the target management path will survive. Reboot only the target router VM. Repeat the bridge, WAN, PF, enabled-jail, DHCP, DNS, client routing and Tailscale checks after boot. Verify no staging alias or configuration returned. If the temporary host route disappears after a Proxmox reboot, use the permanent management path or console. Do not rerun bootstrap to restore access.

### Stop, rollback, and acceptance

Stop on duplicate gateway or DHCP responses, unresolved lease collisions, or loss of console access. Stop on unexpected WAN identity, failed activation, missing required IPv6, failed service convergence, or loss of source Omada connectivity. Stop before moving to phase 2. Record the fault and decision.

Before rollback, isolate the target WAN and LAN and stop its production DHCP, RA and Tailscale advertisements. Keep the target isolated while it retains production addresses. Reconcile leases issued by the target against the old server database. Release or quarantine clients, or wait for their actual leases to expire before restoring old DHCP. Restore the recorded source WAN and LAN cables. Restore the old router VM and its recorded autostart setting only after the target is isolated. Verify the old gateway, WAN, DHCP, DNS, AP connectivity and client paths. Do not power off or rebuild the source Proxmox host as a router rollback. If leases conflict or ISP authorization changed, keep both routers isolated. Resolve the condition through the console and ISP procedure before the source router resumes.

Accept phase 1 only after the required checks and reboot pass during the recorded observation window. Record the results, exceptions, start and end times, operator, and approver signature. Keep the old router stopped and its autostart disabled after acceptance. Begin phase 2 only after this acceptance.

## Phase 2 — Omada controller migration

### Entry gate and inventory

Start only after Phase 1 acceptance. The production router and its LAN must pass the Phase 1 tests. The source controller and every managed device must remain reachable on that LAN. Keep the independent management path available.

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

   Apply both changes together with the persistent production Ansible access path, inventory, and variables established in Phase 1. Do not use the staging override. Removing the reservation also removes its generated static DNS record. Do not make this change during staging.
4. Query `omada.int.jseba.dev` through the production client DNS path after caches expire or are cleared. The A answer must be `172.16.0.69`, not the source address. Open the target UI by that name and verify device connectivity again. If DNS, the UI, or device connectivity fails, stop retirement. Restore the recorded DNS and reservation configuration through the same Ansible path as appropriate. Do not proceed to Phase 3 until the fault is resolved.
5. Record the final device count, client and DNS results, observation window, source service state, and backup location. Obtain signed Phase 2 acceptance before Phase 3.

References: [TP-Link controller migration](https://www.tp-link.com/us/document/13126/), [Omada ports](https://www.tp-link.com/us/document/13090/), and [FreeBSD omada5 port](https://www.freshports.org/net-mgmt/omada5/).

## Phase 3 — Transfer the old Proxmox host

### Entry gate and maintenance record

Do not start until phases 1 and 2 have signed acceptance. Their observation windows must have passed. Keep the new router and Omada controller in service throughout this phase. The repository identifies the router as VM `4000` on `pve1` at `172.16.254.1`. Verify the live identities before work. Do not stop, move, reboot, or alter that VM or its host.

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
9. Verify the target member's identity, cluster membership, version compatibility, and SHA-256 API certificate fingerprint through a trusted independent channel. `pve1` at `172.16.254.1` is a candidate only after this confirmation.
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

Verify that the router VM remains running on its original target host. From a LAN client, renew a DHCP lease and verify the expected gateway and DNS. Resolve an internal name and an external name. Verify Internet access and the expected ad-filtering behavior. Verify Omada devices remain connected to the target controller. Record results and the observation window.

If any validation fails, stop. Preserve evidence and retain the backups. Before source removal, restore service through the approved source recovery plan. After removal or reinstall, recover required guests and host data from tested backups onto an approved isolated host. Do not boot the old cluster configuration or blindly rejoin the source. Escalate quorum, storage, or identity errors before further changes.

Record the operator, approver, start and end times, and observation window. Record cluster status, client results, exceptions, and signed phase acceptance in the maintenance record.

## Configuration sources

- [Shared production topology](group_vars/routers.yml)
- [Production service values and reservations](host_vars/router.yml)
- [Staging overrides](staging.yml)
- [Management inventory](inventory.yml)
- [Production authorization guard](router.yml)
- [Network activation tasks](roles/router_network/tasks/main.yml)
- [Detached network activation](roles/router_network/templates/apply-network.sh.j2)
- [Bastille address configuration](roles/bastille/tasks/configure.yml)

These sources establish intended configuration. The maintenance record establishes live values and acceptance evidence.

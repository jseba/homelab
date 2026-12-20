#!/usr/bin/env python3
"""Fail-closed declarative host OpenZFS pool and dataset reconciler.

Supports both RAID10 (`mirror` + `spares`, e.g. k8s-ssd-01) and RAIDZ2
(`raidz2` with single-drive-at-a-time OpenZFS 2.3+ expansion, e.g. k8s-hdd-01).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

WWN_RE = re.compile(r"^/dev/disk/by-id/wwn-0x[0-9a-f]{16}$")
POOL_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
PROTECTED_MOUNTS = {"/", "/var", "/boot", "/boot/efi", "/boot/efi-backup", "/sysroot"}


class ReconcileError(RuntimeError):
    """Fail-closed error raised whenever a safety invariant or command fails."""


def log(msg: str) -> None:
    print(f"[reconcile-zfs-pool] {msg}", flush=True)


def run_cmd(argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(argv, capture_output=True, text=True)
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise ReconcileError(f"command {' '.join(argv)} failed (rc={res.returncode}): {detail}")
    return res


def base_block_name(dev_path: str) -> str:
    name = os.path.basename(dev_path)
    m = re.match(r"^(nvme\d+n\d+)p\d+$", name)
    if m:
        return m.group(1)
    m = re.match(r"^([a-z]+)\d+$", name)
    if m:
        return m.group(1)
    return name


def resolve_wwn_device(wwn_path: str, *, sysfs_root: Path) -> tuple[str, str]:
    if not WWN_RE.match(wwn_path):
        raise ReconcileError(f"disk must be a whole-disk /dev/disk/by-id/wwn-0x<16hex> path: {wwn_path}")
    p = Path(wwn_path)
    if not p.is_symlink():
        raise ReconcileError(f"disk WWN symlink missing: {wwn_path}")
    real_dev = os.path.realpath(wwn_path)
    try:
        st = os.stat(real_dev)
    except OSError as exc:
        raise ReconcileError(f"cannot stat resolved device {wwn_path} -> {real_dev}: {exc}") from exc
    if not stat.S_ISBLK(st.st_mode):
        raise ReconcileError(f"resolved target is not a block device: {wwn_path} -> {real_dev}")
    dev_name = os.path.basename(real_dev)
    if (sysfs_root / "class" / "block" / dev_name / "partition").exists():
        raise ReconcileError(f"resolved target is a partition, not a whole disk: {wwn_path} -> {real_dev}")
    return real_dev, dev_name


def collect_protected_base_devs(
    spec: dict,
    pool_name: str,
    *,
    sysfs_root: Path,
) -> set[str]:
    protected: set[str] = set()

    for key in ("protected_boot_wwns", "protected_lvm_wwns"):
        for wwn in spec.get(key) or []:
            if Path(wwn).exists():
                protected.add(base_block_name(os.path.realpath(wwn)))

    # Protect all mdadm RAID slaves.
    block_dir = sysfs_root / "block"
    if block_dir.is_dir():
        for md in block_dir.glob("md*"):
            slaves_dir = md / "slaves"
            if slaves_dir.is_dir():
                for slave in slaves_dir.iterdir():
                    protected.add(base_block_name(slave.name))

    # Protect any whole disk backing OS/boot mountpoints via lsblk.
    lsblk = run_cmd(["lsblk", "-J", "-o", "NAME,PKNAME,MOUNTPOINTS,TYPE"], check=False)
    if lsblk.returncode == 0 and lsblk.stdout.strip():
        data = json.loads(lsblk.stdout)
        def walk(nodes: list[dict], ancestor_disk: str | None = None) -> None:
            for node in nodes:
                name = str(node.get("name", ""))
                ntype = node.get("type")
                current_disk = name if ntype == "disk" else (ancestor_disk or node.get("pkname"))
                mounts = set(m for m in (node.get("mountpoints") or []) if m)
                if mounts & PROTECTED_MOUNTS and current_disk:
                    protected.add(base_block_name(current_disk))
                walk(node.get("children") or [], current_disk)
        walk(data.get("blockdevices") or [])

    # Protect any disk belonging to another imported ZFS pool.
    zlist = run_cmd(["zpool", "list", "-H", "-o", "name"], check=False)
    if zlist.returncode == 0:
        for other in (line.strip() for line in zlist.stdout.splitlines() if line.strip()):
            if other == pool_name:
                continue
            zst = run_cmd(["zpool", "status", "-P", other], check=False)
            if zst.returncode == 0:
                for tok in re.findall(r"(/dev/\S+)", zst.stdout):
                    protected.add(base_block_name(os.path.realpath(tok) if os.path.exists(tok) else tok))

    # Protect any disk carrying an LVM PV.
    pvs = run_cmd(["pvs", "--noheadings", "-o", "pv_name"], check=False)
    if pvs.returncode == 0:
        for line in pvs.stdout.splitlines():
            pv = line.strip()
            if pv:
                protected.add(base_block_name(os.path.realpath(pv) if os.path.exists(pv) else pv))

    return protected


def assert_disk_rotational_and_unprotected(
    wwn_path: str,
    expected_rotational: int,
    protected_devs: set[str],
    *,
    sysfs_root: Path,
) -> tuple[str, str]:
    real_dev, dev_name = resolve_wwn_device(wwn_path, sysfs_root=sysfs_root)
    if dev_name in protected_devs:
        raise ReconcileError(f"refusing protected boot/OS/other-pool/LVM disk: {wwn_path} ({real_dev})")
    rota_path = sysfs_root / "block" / dev_name / "queue" / "rotational"
    if not rota_path.is_file():
        raise ReconcileError(f"missing rotational sysfs attribute for {wwn_path} ({rota_path})")
    actual_rota = rota_path.read_text(encoding="utf-8").strip()
    if actual_rota != str(expected_rotational):
        raise ReconcileError(
            f"disk {wwn_path} ({dev_name}) rotational={actual_rota}, expected {expected_rotational}"
        )
    return real_dev, dev_name


def assert_disk_clean(wwn_path: str, real_dev: str, dev_name: str, *, sysfs_root: Path) -> None:
    dev_sys = sysfs_root / "block" / dev_name
    if dev_sys.is_dir():
        for child in dev_sys.iterdir():
            if (child / "partition").exists():
                raise ReconcileError(f"disk {wwn_path} ({real_dev}) has existing partition {child.name}")

    blkid = run_cmd(["blkid", "-p", "-o", "export", real_dev], check=False)
    if blkid.returncode == 0 and blkid.stdout.strip():
        raise ReconcileError(
            f"disk {wwn_path} ({real_dev}) contains unexpected filesystem/label signature: {blkid.stdout.strip()}"
        )

    zdb = run_cmd(["zdb", "-l", real_dev], check=False)
    if zdb.returncode == 0 and re.search(r"^\s*name:\s*'", zdb.stdout, re.M):
        raise ReconcileError(f"disk {wwn_path} ({real_dev}) contains an existing ZFS label")


def parse_zpool_status_devices(status_text: str) -> tuple[set[str], set[str], str | None]:
    data_devs: set[str] = set()
    spare_devs: set[str] = set()
    raidz_vdev: str | None = None
    section = "data"
    for line in status_text.splitlines():
        stripped = line.strip()
        if stripped == "spares":
            section = "spares"
            continue
        if stripped in {"logs", "cache", "special", "dedup"}:
            section = "other"
            continue
        m_vdev = re.match(r"^(raidz2-\d+)\b", stripped)
        if m_vdev and raidz_vdev is None:
            raidz_vdev = m_vdev.group(1)
            continue
        m_dev = re.match(r"^(/dev/\S+)\b", stripped)
        if m_dev:
            tok = m_dev.group(1)
            resolved = os.path.realpath(tok) if os.path.exists(tok) else tok
            base = base_block_name(resolved)
            if section == "spares":
                spare_devs.add(base)
            elif section == "data":
                data_devs.add(base)
    return data_devs, spare_devs, raidz_vdev


def reconcile_property(tool: str, target: str, prop: str, desired: str, mode: str) -> bool:
    cur = run_cmd([tool, "get", "-H", "-o", "value", prop, target]).stdout.strip()
    if cur == desired:
        return False
    if mode == "plan":
        log(f"PLAN: {tool} set {prop}={desired} {target} (current={cur})")
    else:
        log(f"APPLY: {tool} set {prop}={desired} {target} (current={cur})")
        run_cmd([tool, "set", f"{prop}={desired}", target])
    return True


def reconcile_marker(mountpoint: Path, marker_name: str, marker_value: str, mode: str) -> bool:
    marker_path = mountpoint / marker_name
    expected_bytes = f"{marker_value}\n".encode("utf-8")
    if marker_path.is_symlink():
        raise ReconcileError(f"marker {marker_path} is a symlink; refusing to continue")
    if marker_path.exists():
        if not marker_path.is_file():
            raise ReconcileError(f"marker {marker_path} is not a regular file")
        actual = marker_path.read_bytes()
        if actual != expected_bytes:
            raise ReconcileError(
                f"marker {marker_path} content mismatch: got {actual!r}, expected {expected_bytes!r}"
            )
        cur_mode = stat.S_IMODE(marker_path.stat().st_mode)
        if cur_mode != 0o444:
            if mode == "plan":
                log(f"PLAN: chmod 0444 {marker_path}")
            else:
                log(f"APPLY: chmod 0444 {marker_path}")
                os.chmod(marker_path, 0o444)
            return True
        return False

    if mode == "plan":
        log(f"PLAN: write 0444 marker {marker_path}")
        return True

    log(f"APPLY: write 0444 marker {marker_path}")
    fd, tmp_name = tempfile.mkstemp(prefix=f"{marker_name}.tmp.", dir=str(mountpoint))
    try:
        os.write(fd, expected_bytes)
        os.fsync(fd)
        os.close(fd)
        os.chmod(tmp_name, 0o444)
        os.link(tmp_name, str(marker_path))
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return True


def reconcile_mountpoint_permissions(
    mountpoint: Path,
    owner_uid: int | None,
    owner_gid: int | None,
    mode_str: str | None,
    mode: str,
) -> bool:
    if owner_uid is None and owner_gid is None and mode_str is None:
        return False
    if not mountpoint.exists():
        if mode == "plan":
            if owner_uid is not None or owner_gid is not None:
                log(f"PLAN: chown {owner_uid if owner_uid is not None else -1}:{owner_gid if owner_gid is not None else -1} {mountpoint}")
            if mode_str is not None:
                log(f"PLAN: chmod {mode_str} {mountpoint}")
            return True
        raise ReconcileError(f"dataset mountpoint {mountpoint} does not exist")
    st = mountpoint.stat()
    changed = False
    target_uid = st.st_uid if owner_uid is None else int(owner_uid)
    target_gid = st.st_gid if owner_gid is None else int(owner_gid)
    if st.st_uid != target_uid or st.st_gid != target_gid:
        changed = True
        if mode == "plan":
            log(f"PLAN: chown {target_uid}:{target_gid} {mountpoint} (current={st.st_uid}:{st.st_gid})")
        else:
            log(f"APPLY: chown {target_uid}:{target_gid} {mountpoint} (current={st.st_uid}:{st.st_gid})")
            os.chown(mountpoint, target_uid, target_gid)
    if mode_str is not None:
        target_mode = int(str(mode_str), 8)
        cur_mode = stat.S_IMODE(st.st_mode)
        if cur_mode != target_mode:
            changed = True
            if mode == "plan":
                log(f"PLAN: chmod {oct(target_mode)} {mountpoint} (current={oct(cur_mode)})")
            else:
                log(f"APPLY: chmod {oct(target_mode)} {mountpoint} (current={oct(cur_mode)})")
                os.chmod(mountpoint, target_mode)
    return changed


def reconcile_datasets(pool_spec: dict, mode: str, pool_exists: bool) -> bool:
    changed = False
    for ds in pool_spec.get("datasets") or []:
        name = ds["name"]
        mountpoint = ds.get("mountpoint", "none")
        canmount = ds.get("canmount", "off" if mountpoint == "none" else "on")
        recordsize = ds.get("recordsize", "inherit")
        rootcontext = ds.get("rootcontext")
        defcontext = ds.get("defcontext")

        exists = pool_exists and run_cmd(["zfs", "list", "-H", "-o", "name", name], check=False).returncode == 0
        if not exists:
            cmd = ["zfs", "create", "-o", f"mountpoint={mountpoint}", "-o", f"canmount={canmount}"]
            if recordsize != "inherit":
                cmd.extend(["-o", f"recordsize={recordsize}"])
            if rootcontext:
                cmd.extend(["-o", f"rootcontext={rootcontext}"])
            if defcontext:
                cmd.extend(["-o", f"defcontext={defcontext}"])
            cmd.append(name)
            changed = True
            if mode == "plan":
                log(f"PLAN: {' '.join(cmd)}")
                if mountpoint != "none" and ds.get("marker_name"):
                    log(f"PLAN: write 0444 marker {mountpoint}/{ds['marker_name']}")
                continue
            log(f"APPLY: {' '.join(cmd)}")
            run_cmd(cmd)
        else:
            changed |= reconcile_property("zfs", name, "mountpoint", mountpoint, mode)
            changed |= reconcile_property("zfs", name, "canmount", canmount, mode)
            if recordsize != "inherit":
                changed |= reconcile_property("zfs", name, "recordsize", recordsize, mode)
            if rootcontext:
                changed |= reconcile_property("zfs", name, "rootcontext", rootcontext, mode)
            if defcontext:
                changed |= reconcile_property("zfs", name, "defcontext", defcontext, mode)

        if mountpoint != "none" and canmount != "off":
            mounted = run_cmd(["zfs", "get", "-H", "-o", "value", "mounted", name]).stdout.strip()
            if mounted != "yes":
                changed = True
                if mode == "plan":
                    log(f"PLAN: zfs mount {name}")
                    continue
                log(f"APPLY: zfs mount {name}")
                run_cmd(["zfs", "mount", name])
            if ds.get("marker_name") and ds.get("marker_value"):
                changed |= reconcile_marker(Path(mountpoint), ds["marker_name"], ds["marker_value"], mode)
            changed |= reconcile_mountpoint_permissions(
                Path(mountpoint),
                ds.get("owner_uid"),
                ds.get("owner_gid"),
                ds.get("mode"),
                mode,
            )
    return changed


def reconcile_pool(spec: dict, mode: str, *, sysfs_root: Path = Path("/sys")) -> bool:
    if mode not in {"plan", "apply"}:
        raise ReconcileError(f"mode must be 'plan' or 'apply', got {mode!r}")

    pool = spec["pool"]
    pool_name = pool["name"]
    if not POOL_NAME_RE.match(pool_name):
        raise ReconcileError(f"invalid pool name: {pool_name!r}")
    vdev_type = pool["vdev_type"]
    if vdev_type not in {"mirror", "raidz2"}:
        raise ReconcileError(f"unsupported vdev_type: {vdev_type!r}")
    expected_rotational = int(pool["expected_rotational"])

    protected_devs = collect_protected_base_devs(spec, pool_name, sysfs_root=sysfs_root)

    # Validate all declared WWIDs and guarantee uniqueness.
    resolved_map: dict[str, tuple[str, str]] = {}
    seen_base: set[str] = set()
    declared_wwns: list[str] = []
    if vdev_type == "mirror":
        mirrors = pool.get("mirrors") or []
        spares = pool.get("spares") or []
        if not mirrors:
            raise ReconcileError(f"pool {pool_name}: mirrors list must be non-empty")
        for idx, pair in enumerate(mirrors):
            if len(pair) < 2:
                raise ReconcileError(f"pool {pool_name}: mirror-{idx} requires at least 2 disks")
            declared_wwns.extend(pair)
        declared_wwns.extend(spares)
    else:
        disks = pool.get("disks") or []
        if len(disks) < 6:
            raise ReconcileError(f"pool {pool_name}: raidz2 requires at least 6 disks")
        declared_wwns.extend(disks)

    for wwn in declared_wwns:
        real_dev, dev_name = assert_disk_rotational_and_unprotected(
            wwn, expected_rotational, protected_devs, sysfs_root=sysfs_root
        )
        if dev_name in seen_base:
            raise ReconcileError(f"duplicate underlying block device {dev_name} for {wwn}")
        seen_base.add(dev_name)
        resolved_map[wwn] = (real_dev, dev_name)

    pool_imported = run_cmd(["zpool", "list", "-H", "-o", "name", pool_name], check=False).returncode == 0
    pool_importable = False
    if not pool_imported:
        imp = run_cmd(["zpool", "import", "-d", "/dev/disk/by-id"], check=False)
        if re.search(rf"^\s*pool:\s*{re.escape(pool_name)}\s*$", imp.stdout, re.M):
            pool_importable = True

    changed = False

    if not pool_imported and not pool_importable:
        for wwn, (real_dev, dev_name) in resolved_map.items():
            assert_disk_clean(wwn, real_dev, dev_name, sysfs_root=sysfs_root)

        cmd = [
            "zpool", "create",
            "-o", f"ashift={pool['ashift']}",
            "-o", f"autotrim={pool['autotrim']}",
            "-o", f"cachefile={pool['cachefile']}",
            "-O", f"compression={pool['compression']}",
            "-O", f"atime={pool['atime']}",
            "-O", f"xattr={pool['xattr']}",
            "-O", f"recordsize={pool['recordsize']}",
            "-O", f"mountpoint={pool['mountpoint']}",
        ]
        if pool.get("sync"):
            cmd.extend(["-O", f"sync={pool['sync']}"])
        cmd.append(pool_name)
        if vdev_type == "mirror":
            for pair in pool["mirrors"]:
                cmd.append("mirror")
                cmd.extend(pair)
            if pool.get("spares"):
                cmd.append("spare")
                cmd.extend(pool["spares"])
        else:
            cmd.append("raidz2")
            cmd.extend(pool["disks"])

        changed = True
        if mode == "plan":
            log(f"PLAN: {' '.join(cmd)}")
            reconcile_datasets(pool, mode="plan", pool_exists=False)
            return True

        log(f"APPLY: {' '.join(cmd)}")
        run_cmd(cmd)
        reconcile_datasets(pool, mode="apply", pool_exists=True)
        return True

    if not pool_imported and pool_importable:
        changed = True
        if mode == "plan":
            log(f"PLAN: zpool import -d /dev/disk/by-id -o cachefile={pool['cachefile']} -N {pool_name}")
            return True
        log(f"APPLY: zpool import -d /dev/disk/by-id -o cachefile={pool['cachefile']} -N {pool_name}")
        run_cmd(["zpool", "import", "-d", "/dev/disk/by-id", "-o", f"cachefile={pool['cachefile']}", "-N", pool_name])

    health = run_cmd(["zpool", "list", "-H", "-o", "health", pool_name]).stdout.strip()
    if health != "ONLINE":
        raise ReconcileError(f"pool {pool_name} is not ONLINE (health={health}); refusing to modify")

    status_out = run_cmd(["zpool", "status", "-P", pool_name]).stdout
    if re.search(r"resilver in progress|scrub in progress|expand:|expansion in progress", status_out, re.I):
        raise ReconcileError(f"pool {pool_name} has an active scrub, resilver, or expansion; refusing to modify")

    changed |= reconcile_property("zpool", pool_name, "autotrim", str(pool["autotrim"]), mode)
    changed |= reconcile_property("zpool", pool_name, "cachefile", str(pool["cachefile"]), mode)
    changed |= reconcile_property("zfs", pool_name, "compression", str(pool["compression"]), mode)
    changed |= reconcile_property("zfs", pool_name, "atime", str(pool["atime"]), mode)
    changed |= reconcile_property("zfs", pool_name, "xattr", str(pool["xattr"]), mode)
    changed |= reconcile_property("zfs", pool_name, "recordsize", str(pool["recordsize"]), mode)
    changed |= reconcile_property("zfs", pool_name, "mountpoint", str(pool["mountpoint"]), mode)
    if pool.get("sync"):
        changed |= reconcile_property("zfs", pool_name, "sync", str(pool["sync"]), mode)

    data_devs, spare_devs, raidz_vdev = parse_zpool_status_devices(status_out)

    if vdev_type == "mirror":
        for idx, pair in enumerate(pool["mirrors"]):
            present = 0
            missing = 0
            for wwn in pair:
                _, dev_name = resolved_map[wwn]
                if dev_name in spare_devs:
                    raise ReconcileError(f"mirror-{idx} disk {wwn} ({dev_name}) is currently a spare; refusing to mutate")
                if dev_name in data_devs:
                    present += 1
                else:
                    missing += 1
            if missing == 0:
                continue
            if present > 0:
                raise ReconcileError(
                    f"mirror-{idx} is partially present in {pool_name} (present={present}, missing={missing})"
                )
            for wwn in pair:
                real_dev, dev_name = resolved_map[wwn]
                assert_disk_clean(wwn, real_dev, dev_name, sysfs_root=sysfs_root)
            changed = True
            cmd = ["zpool", "add", "-o", f"ashift={pool['ashift']}", pool_name, "mirror", *pair]
            if mode == "plan":
                log(f"PLAN: {' '.join(cmd)}")
            else:
                log(f"APPLY: {' '.join(cmd)}")
                run_cmd(cmd)

        for wwn in pool.get("spares") or []:
            real_dev, dev_name = resolved_map[wwn]
            if dev_name in data_devs:
                raise ReconcileError(f"spare disk {wwn} ({dev_name}) is already a data member of {pool_name}")
            if dev_name in spare_devs:
                continue
            assert_disk_clean(wwn, real_dev, dev_name, sysfs_root=sysfs_root)
            changed = True
            cmd = ["zpool", "add", pool_name, "spare", wwn]
            if mode == "plan":
                log(f"PLAN: {' '.join(cmd)}")
            else:
                log(f"APPLY: {' '.join(cmd)}")
                run_cmd(cmd)
    else:
        # RAIDZ2 single-drive-at-a-time OpenZFS expansion guard (6 -> 9 drives).
        new_disks = [wwn for wwn in pool["disks"] if resolved_map[wwn][1] not in data_devs]
        if new_disks:
            if not raidz_vdev:
                raise ReconcileError(f"could not locate raidz2 vdev in zpool status for {pool_name}")
            for wwn in new_disks:
                real_dev, dev_name = resolved_map[wwn]
                assert_disk_clean(wwn, real_dev, dev_name, sysfs_root=sysfs_root)
            next_disk = new_disks[0]
            changed = True
            cmd = ["zpool", "attach", pool_name, raidz_vdev, next_disk]
            if mode == "plan":
                log(f"PLAN: {' '.join(cmd)} (1 of {len(new_disks)} pending RAIDZ2 expansion disk(s))")
            else:
                log(f"APPLY: {' '.join(cmd)} (1 of {len(new_disks)} pending RAIDZ2 expansion disk(s))")
                run_cmd(cmd)

    changed |= reconcile_datasets(pool, mode=mode, pool_exists=True)
    if not changed:
        log(f"unchanged: pool={pool_name}")
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Declarative host OpenZFS pool reconciler")
    parser.add_argument("--mode", choices=("plan", "apply"), default="plan")
    parser.add_argument("--spec", required=True, help="Path to rendered JSON pool spec")
    parser.add_argument("--sysfs-root", default="/sys")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    reconcile_pool(spec, args.mode, sysfs_root=Path(args.sysfs_root))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReconcileError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)

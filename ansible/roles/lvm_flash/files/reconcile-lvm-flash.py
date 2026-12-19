#!/usr/bin/env python3
"""Fail-closed declarative host reconciler for symmetric 1.6 TB LINSTOR LVM thin flash pools.

Supports:
  - `h740p_vd1` (kcp01..03): selects the sole non-root 2x800 GB H740P RAID0 VD1 (~1.6 TB),
    refusing VD0/OS disks and any disk with unexpected partitions or signatures.
  - `striped_wwn` (kssd01): creates a 2-way striped LVM thin-pool (-i 2 -I 64k) across exact
    Bays 2-3 SATA SSD WWNs, refusing Bays 0-1 OS mirror and k8s-ssd-01 SAS SSDs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

WWN_RE = re.compile(r"^/dev/disk/by-id/wwn-0x[0-9a-f]{16}$")
PROTECTED_MOUNTS = {"/", "/var", "/boot", "/boot/efi", "/boot/efi-backup", "/sysroot"}


class ReconcileError(RuntimeError):
    """Fail-closed error raised whenever a safety invariant or LVM command fails."""


def log(msg: str) -> None:
    print(f"[reconcile-lvm-flash] {msg}", flush=True)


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


def collect_protected_base_devs(spec: dict, *, sysfs_root: Path) -> set[str]:
    protected: set[str] = set()

    for key in ("protected_boot_wwns", "protected_zfs_wwns"):
        for wwn in spec.get(key) or []:
            if Path(wwn).exists():
                protected.add(base_block_name(os.path.realpath(wwn)))

    block_dir = sysfs_root / "block"
    if block_dir.is_dir():
        for md in block_dir.glob("md*"):
            slaves_dir = md / "slaves"
            if slaves_dir.is_dir():
                for slave in slaves_dir.iterdir():
                    protected.add(base_block_name(slave.name))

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

    if shutil.which("zpool"):
        zlist = run_cmd(["zpool", "list", "-H", "-o", "name"], check=False)
        if zlist.returncode == 0:
            for pool in (line.strip() for line in zlist.stdout.splitlines() if line.strip()):
                zst = run_cmd(["zpool", "status", "-P", pool], check=False)
                if zst.returncode == 0:
                    for tok in re.findall(r"(/dev/\S+)", zst.stdout):
                        protected.add(base_block_name(os.path.realpath(tok) if os.path.exists(tok) else tok))

    return protected


def get_existing_pvs() -> dict[str, str]:
    """Return mapping of base block device name -> VG name (or '' if orphan PV)."""
    res = run_cmd(["pvs", "--noheadings", "--separator", "|", "-o", "pv_name,vg_name"], check=False)
    mapping: dict[str, str] = {}
    if res.returncode != 0:
        return mapping
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("|", 1)]
        pv_path = parts[0]
        vg_name = parts[1] if len(parts) > 1 else ""
        resolved = os.path.realpath(pv_path) if os.path.exists(pv_path) else pv_path
        mapping[base_block_name(resolved)] = vg_name
    return mapping


def assert_disk_clean_for_lvm(
    label: str,
    real_dev: str,
    dev_name: str,
    vg_name: str,
    existing_pvs: dict[str, str],
    *,
    sysfs_root: Path,
) -> bool:
    """Return True if already a PV of vg_name, False if clean and ready for pvcreate."""
    if dev_name in existing_pvs:
        owner = existing_pvs[dev_name]
        if owner == vg_name:
            return True
        raise ReconcileError(
            f"disk {label} ({real_dev}) is already an LVM PV owned by VG {owner or '<orphan>'!r}"
        )

    dev_sys = sysfs_root / "block" / dev_name
    if dev_sys.is_dir():
        for child in dev_sys.iterdir():
            if (child / "partition").exists():
                raise ReconcileError(f"disk {label} ({real_dev}) has existing partition {child.name}")

    blkid = run_cmd(["blkid", "-p", "-o", "export", real_dev], check=False)
    if blkid.returncode == 0 and blkid.stdout.strip():
        raise ReconcileError(
            f"disk {label} ({real_dev}) has unexpected signature: {blkid.stdout.strip()}"
        )

    if shutil.which("zdb"):
        zdb = run_cmd(["zdb", "-l", real_dev], check=False)
        if zdb.returncode == 0 and re.search(r"^\s*name:\s*'", zdb.stdout, re.M):
            raise ReconcileError(f"disk {label} ({real_dev}) contains an existing ZFS label")

    return False


def resolve_striped_wwn_targets(
    spec: dict,
    protected_devs: set[str],
    *,
    sysfs_root: Path,
) -> list[tuple[str, str, str]]:
    devices = spec.get("devices") or []
    stripes = int(spec.get("stripes", 2))
    if len(devices) != stripes or stripes < 2:
        raise ReconcileError(f"striped_wwn requires {stripes} exact WWN devices, got {len(devices)}")

    targets: list[tuple[str, str, str]] = []
    seen_base: set[str] = set()
    for wwn in devices:
        if not WWN_RE.match(wwn):
            raise ReconcileError(f"device must be a whole-disk /dev/disk/by-id/wwn-0x<16hex> path: {wwn}")
        if wwn in (spec.get("protected_boot_wwns") or []) or wwn in (spec.get("protected_zfs_wwns") or []):
            raise ReconcileError(f"refusing protected boot/ZFS WWN in lvm_flash: {wwn}")
        p = Path(wwn)
        if not p.is_symlink():
            raise ReconcileError(f"LVM flash WWN symlink missing: {wwn}")
        real_dev = os.path.realpath(wwn)
        try:
            st = os.stat(real_dev)
        except OSError as exc:
            raise ReconcileError(f"cannot stat {wwn} -> {real_dev}: {exc}") from exc
        if not stat.S_ISBLK(st.st_mode):
            raise ReconcileError(f"resolved target is not a block device: {wwn} -> {real_dev}")
        dev_name = os.path.basename(real_dev)
        if (sysfs_root / "class" / "block" / dev_name / "partition").exists():
            raise ReconcileError(f"resolved target is a partition, not a whole disk: {wwn} -> {real_dev}")
        if dev_name in protected_devs:
            raise ReconcileError(f"refusing protected boot/OS/ZFS disk: {wwn} ({real_dev})")
        rota_path = sysfs_root / "block" / dev_name / "queue" / "rotational"
        if not rota_path.is_file() or rota_path.read_text(encoding="utf-8").strip() != "0":
            raise ReconcileError(f"LVM flash device {wwn} ({dev_name}) is not a non-rotational SSD")
        if dev_name in seen_base:
            raise ReconcileError(f"duplicate underlying block device {dev_name} for {wwn}")
        seen_base.add(dev_name)
        targets.append((wwn, real_dev, dev_name))
    return targets


def resolve_h740p_vd1_target(
    spec: dict,
    protected_devs: set[str],
) -> list[tuple[str, str, str]]:
    min_bytes = int(spec["h740p_min_bytes"])
    max_bytes = int(spec["h740p_max_bytes"])
    res = run_cmd(["lsblk", "-J", "-b", "-d", "-o", "NAME,PATH,SIZE,ROTA,TYPE"])
    data = json.loads(res.stdout)

    candidates: list[tuple[str, str, str]] = []
    for dev in data.get("blockdevices") or []:
        if dev.get("type") != "disk":
            continue
        name = str(dev.get("name", ""))
        path = str(dev.get("path", f"/dev/{name}"))
        size = int(dev.get("size", 0))
        rota = dev.get("rota")
        if name in protected_devs:
            continue
        if rota in (True, 1, "1"):
            continue
        if min_bytes <= size <= max_bytes:
            candidates.append((path, path, name))

    if len(candidates) != 1:
        raise ReconcileError(
            f"expected exactly 1 unprotected non-rotational H740P VD1 disk in [{min_bytes}, {max_bytes}] bytes; "
            f"found {len(candidates)}: {[c[0] for c in candidates]}"
        )
    return candidates


def reconcile_lvm_flash(spec: dict, mode: str, *, sysfs_root: Path = Path("/sys")) -> bool:
    if mode not in {"plan", "apply"}:
        raise ReconcileError(f"mode must be 'plan' or 'apply', got {mode!r}")

    vg_name = spec["vg_name"]
    thinpool_name = spec["thinpool_name"]
    flash_mode = spec["mode"]
    extents = spec.get("extents", "95%FREE")
    chunk_size = spec.get("chunk_size", "64k")
    stripes = int(spec.get("stripes", 1))
    stripe_size = spec.get("stripe_size", "64k")

    protected_devs = collect_protected_base_devs(spec, sysfs_root=sysfs_root)
    existing_pvs = get_existing_pvs()

    if flash_mode == "striped_wwn":
        targets = resolve_striped_wwn_targets(spec, protected_devs, sysfs_root=sysfs_root)
    elif flash_mode == "h740p_vd1":
        targets = resolve_h740p_vd1_target(spec, protected_devs)
    else:
        raise ReconcileError(f"unsupported lvm_flash mode: {flash_mode!r}")

    pv_owned_flags: list[tuple[str, str, str, bool]] = []
    for pv_arg, real_dev, dev_name in targets:
        already_in_vg = assert_disk_clean_for_lvm(
            pv_arg, real_dev, dev_name, vg_name, existing_pvs, sysfs_root=sysfs_root
        )
        pv_owned_flags.append((pv_arg, real_dev, dev_name, already_in_vg))

    vg_exists = run_cmd(["vgs", "--noheadings", "-o", "vg_name", vg_name], check=False).returncode == 0
    lv_exists = (
        run_cmd(["lvs", "--noheadings", "-o", "lv_name", f"{vg_name}/{thinpool_name}"], check=False).returncode == 0
    )

    if vg_exists and lv_exists:
        expected_base = {dev_name for _, _, dev_name, _ in pv_owned_flags}
        actual_vg_pvs = {dev for dev, owner in existing_pvs.items() if owner == vg_name}
        if actual_vg_pvs != expected_base:
            raise ReconcileError(
                f"VG {vg_name} PV membership mismatch: actual={sorted(actual_vg_pvs)}, expected={sorted(expected_base)}"
            )
        log(f"unchanged: {vg_name}/{thinpool_name} active on {sorted(actual_vg_pvs)}")
        return False

    if vg_exists and not lv_exists:
        # Ensure all target devices already belong to this VG (do not silently mix partial VGs).
        missing_in_vg = [pv_arg for pv_arg, _, _, in_vg in pv_owned_flags if not in_vg]
        if missing_in_vg:
            raise ReconcileError(
                f"VG {vg_name} already exists without thin-pool {thinpool_name} and is missing PVs: {missing_in_vg}"
            )

    commands: list[list[str]] = []
    if not vg_exists:
        pv_args = [pv_arg for pv_arg, _, _, _ in pv_owned_flags]
        for pv_arg, _, _, in_vg in pv_owned_flags:
            if not in_vg:
                commands.append(["pvcreate", "--yes", pv_arg])
        commands.append(["vgcreate", vg_name, *pv_args])

    if not lv_exists:
        lv_cmd = ["lvcreate", "--yes", "--type", "thin-pool"]
        if stripes > 1:
            lv_cmd.extend(["-i", str(stripes), "-I", str(stripe_size)])
        lv_cmd.extend(["-c", str(chunk_size), "-l", str(extents), "-n", thinpool_name, vg_name])
        commands.append(lv_cmd)

    if mode == "plan":
        for cmd in commands:
            log(f"PLAN: {' '.join(cmd)}")
        return True

    for cmd in commands:
        log(f"APPLY: {' '.join(cmd)}")
        run_cmd(cmd)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Declarative host LINSTOR LVM thin flash reconciler")
    parser.add_argument("--mode", choices=("plan", "apply"), default="plan")
    parser.add_argument("--spec", required=True, help="Path to rendered JSON LVM flash spec")
    parser.add_argument("--sysfs-root", default="/sys")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    reconcile_lvm_flash(spec, args.mode, sysfs_root=Path(args.sysfs_root))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReconcileError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)

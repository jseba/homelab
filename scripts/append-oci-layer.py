#!/usr/bin/env python3
"""Deterministically append an extra tar layer to a local OCI/Docker image tarball.

Designed for rootless multi-layer `apko` builds (`homelab-ci`, `atlantis`) so CI
assembles the final image tarball completely offline with zero registry staging
tags and zero `"delete"` permissions (ADR 0004 / LAB-158).

Uses Python 3 standard library only (zero third-party packages, zero sockets).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile


DEFAULT_LAYER_MEDIA_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"
GZIP_MAGIC = b"\x1f\x8b"


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _norm_tar_path(path: str) -> str:
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def _load_uncompressed_layer(extra_layer_path: Path) -> bytes:
    raw = extra_layer_path.read_bytes()
    if not raw:
        raise ValueError(f"extra layer is empty: {extra_layer_path}")

    if raw[:2] == GZIP_MAGIC:
        uncompressed = gzip.decompress(raw)
    else:
        uncompressed = raw

    try:
        with tarfile.open(fileobj=io.BytesIO(uncompressed), mode="r:") as tf:
            members = tf.getmembers()
    except tarfile.TarError as exc:
        raise ValueError(f"extra layer is not a valid tar archive: {extra_layer_path}: {exc}") from exc

    if not members:
        raise ValueError(f"extra layer tar archive contains no entries: {extra_layer_path}")

    return uncompressed


def _gzip_deterministic(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=6, mtime=0) as gz:
        gz.write(data)
    return buf.getvalue()


def _add_normalized_bytes(tf: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(payload)
    info.mtime = 0
    info.mode = 0o644
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.type = tarfile.REGTYPE
    tf.addfile(info, io.BytesIO(payload))


def append_oci_layer(
    base_tar: Path,
    extra_layer_tar: Path,
    output_tar: Path,
    repo_tag: str,
) -> dict[str, object]:
    if not repo_tag or ":" not in repo_tag:
        raise ValueError(f"repo_tag must include an explicit tag (e.g. repo:tag), got: {repo_tag!r}")

    uncompressed_layer = _load_uncompressed_layer(extra_layer_tar)
    diff_id = f"sha256:{_sha256_hex(uncompressed_layer)}"
    compressed_layer = _gzip_deterministic(uncompressed_layer)
    layer_digest_hex = _sha256_hex(compressed_layer)
    layer_blob_name = f"{layer_digest_hex}.tar.gz"

    existing_blobs: dict[str, bytes] = {}
    with tarfile.open(base_tar, mode="r:*") as base_tf:
        for member in base_tf.getmembers():
            if not member.isfile():
                continue
            extracted = base_tf.extractfile(member)
            if extracted is None:
                continue
            # Normalize leading "./" so manifest.json lookups are consistent.
            norm_name = _norm_tar_path(member.name)
            existing_blobs[norm_name] = extracted.read()

    if "manifest.json" not in existing_blobs:
        raise ValueError(f"base tarball missing manifest.json: {base_tar}")

    manifest = json.loads(existing_blobs["manifest.json"].decode("utf-8"))
    if not isinstance(manifest, list) or len(manifest) != 1 or not isinstance(manifest[0], dict):
        raise ValueError(f"base tarball manifest.json must contain exactly one image entry: {base_tar}")

    entry = dict(manifest[0])
    old_config_name = _norm_tar_path(str(entry.get("Config", "")))
    if not old_config_name or old_config_name not in existing_blobs:
        raise ValueError(f"base tarball missing config blob {old_config_name!r}: {base_tar}")

    layers = entry.get("Layers")
    if not isinstance(layers, list) or not layers:
        raise ValueError(f"base tarball manifest.json has empty Layers list: {base_tar}")
    norm_layers = [_norm_tar_path(str(layer)) for layer in layers]
    for layer_name in norm_layers:
        if layer_name not in existing_blobs:
            raise ValueError(f"base tarball missing referenced layer {layer_name!r}: {base_tar}")

    config = json.loads(existing_blobs[old_config_name].decode("utf-8"))
    rootfs = config.get("rootfs")
    if not isinstance(rootfs, dict) or rootfs.get("type") != "layers":
        raise ValueError(f"base config missing rootfs.type == 'layers': {base_tar}")
    diff_ids = rootfs.get("diff_ids")
    if not isinstance(diff_ids, list):
        raise ValueError(f"base config missing rootfs.diff_ids list: {base_tar}")

    rootfs["diff_ids"] = list(diff_ids) + [diff_id]

    created_ts = config.get("created")
    if not isinstance(created_ts, str) or not created_ts:
        created_ts = "1970-01-01T00:00:00Z"

    history = config.get("history")
    if not isinstance(history, list):
        history = []
    else:
        history = list(history)
    history.append(
        {
            "created": created_ts,
            "created_by": "scripts/append-oci-layer.py",
            "comment": "offline deterministic OCI layer append",
        }
    )
    config["history"] = history

    new_config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":")).encode("utf-8")
    new_config_digest_hex = _sha256_hex(new_config_bytes)
    new_config_name = f"{new_config_digest_hex}.json"

    entry["Config"] = new_config_name
    entry["Layers"] = norm_layers + [layer_blob_name]
    entry["RepoTags"] = [repo_tag]

    if isinstance(entry.get("LayerSources"), dict):
        layer_sources = dict(entry["LayerSources"])
        media_type = DEFAULT_LAYER_MEDIA_TYPE
        for existing_desc in layer_sources.values():
            if isinstance(existing_desc, dict) and isinstance(existing_desc.get("mediaType"), str):
                media_type = existing_desc["mediaType"]
                break
        layer_sources[diff_id] = {
            "mediaType": media_type,
            "size": len(compressed_layer),
            "digest": f"sha256:{layer_digest_hex}",
        }
        entry["LayerSources"] = layer_sources

    new_manifest_bytes = json.dumps([entry], sort_keys=True, separators=(",", ":")).encode("utf-8")

    # Assemble canonical output archive (preserved layer blobs + new layer + config + manifest).
    out_entries: dict[str, bytes] = {}
    for blob_name, blob_bytes in existing_blobs.items():
        if blob_name in ("manifest.json", old_config_name):
            continue
        out_entries[blob_name] = blob_bytes
    out_entries[layer_blob_name] = compressed_layer
    out_entries[new_config_name] = new_config_bytes
    out_entries["manifest.json"] = new_manifest_bytes

    output_tar.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path_str = tempfile.mkstemp(prefix=".append-oci-layer-", suffix=".tar", dir=str(output_tar.parent))
    tmp_path = Path(tmp_path_str)
    try:
        os.close(fd)
        with tarfile.open(tmp_path, mode="w", format=tarfile.PAX_FORMAT) as out_tf:
            for member_name in sorted(out_entries.keys()):
                _add_normalized_bytes(out_tf, member_name, out_entries[member_name])
        os.replace(tmp_path, output_tar)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    output_sha256 = _sha256_hex(output_tar.read_bytes())
    return {
        "output": str(output_tar),
        "repo_tag": repo_tag,
        "layers": len(entry["Layers"]),
        "diff_id": diff_id,
        "layer_digest": f"sha256:{layer_digest_hex}",
        "config_digest": f"sha256:{new_config_digest_hex}",
        "output_sha256": output_sha256,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministically append an extra tar layer onto a local OCI/Docker tarball."
    )
    parser.add_argument("base_tar", type=Path, help="Input base OCI/Docker image tarball (e.g. .out/base.tar)")
    parser.add_argument("extra_layer_tar", type=Path, help="Extra layer .tar or .tar.gz to append")
    parser.add_argument("output_tar", type=Path, help="Output assembled tarball path (e.g. .out/image.tar)")
    parser.add_argument("repo_tag", help="Target RepoTag recorded in manifest.json (e.g. registry/.../img:tag)")
    args = parser.parse_args(argv)

    result = append_oci_layer(args.base_tar, args.extra_layer_tar, args.output_tar, args.repo_tag)
    print(
        f"Assembled {result['output']} ({result['repo_tag']}, "
        f"layers={result['layers']}, config={result['config_digest']}, "
        f"layer={result['layer_digest']}, tar_sha256={result['output_sha256']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

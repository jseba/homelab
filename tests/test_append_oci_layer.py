"""Unit tests for deterministic offline OCI layer assembly (scripts/append-oci-layer.py / LAB-158)."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/append-oci-layer.py"
BUILD_SH = ROOT / "k8s/apps/woodpecker/toolchain/build.sh"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_tar_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in sorted(files):
            payload = files[name]
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            info.mtime = 0
            info.mode = 0o755 if name.startswith("usr/local/bin/") else 0o644
            info.uid = 0
            info.gid = 0
            tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def _gzip_bytes(data: bytes, mtime: int = 0) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=6, mtime=mtime) as gz:
        gz.write(data)
    return buf.getvalue()


def _write_synthetic_base_tar(path: Path, *, include_layer_sources: bool = False) -> tuple[str, str]:
    base_layer_uncompressed = _make_tar_bytes(
        {
            "etc/os-release": b'ID=wolfi\nNAME="Wolfi"\n',
            "usr/bin/hello": b"#!/bin/sh\necho base\n",
        }
    )
    base_diff_id = f"sha256:{_sha256(base_layer_uncompressed)}"
    base_layer_gz = _gzip_bytes(base_layer_uncompressed, mtime=0)
    base_layer_digest = _sha256(base_layer_gz)
    base_layer_name = f"{base_layer_digest}.tar.gz"

    config = {
        "architecture": "amd64",
        "created": "2026-12-26T00:00:00Z",
        "os": "linux",
        "config": {
            "User": "1000:1000",
            "Env": ["PATH=/usr/local/bin:/usr/bin:/bin"],
        },
        "history": [
            {
                "created": "2026-12-26T00:00:00Z",
                "created_by": "apko",
            }
        ],
        "rootfs": {
            "type": "layers",
            "diff_ids": [base_diff_id],
        },
    }
    config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":")).encode("utf-8")
    config_digest = _sha256(config_bytes)
    config_name = f"{config_digest}.json"

    manifest_entry: dict[str, object] = {
        "Config": config_name,
        "RepoTags": ["registry.apps.jseba.dev/production/sebalabs/homelab/test:base"],
        "Layers": [base_layer_name],
    }
    if include_layer_sources:
        manifest_entry["LayerSources"] = {
            base_diff_id: {
                "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                "size": len(base_layer_gz),
                "digest": f"sha256:{base_layer_digest}",
            }
        }
    manifest_bytes = json.dumps([manifest_entry], sort_keys=True, separators=(",", ":")).encode("utf-8")

    with tarfile.open(path, mode="w") as tf:
        for name, data in (
            (base_layer_name, base_layer_gz),
            (config_name, config_bytes),
            ("manifest.json", manifest_bytes),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 123456789  # Intentionally non-zero to verify normalization.
            info.uid = 1000
            info.gid = 1000
            tf.addfile(info, io.BytesIO(data))

    return base_diff_id, config_name


class AppendOciLayerTests(unittest.TestCase):
    def test_appends_layer_deterministically_and_passes_crane_validate(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            base_tar = tmp / "base.tar"
            base_diff_id, old_config_name = _write_synthetic_base_tar(base_tar, include_layer_sources=False)

            extra_uncompressed = _make_tar_bytes({"usr/local/bin/shellcheck": b"#!/bin/sh\necho ok\n"})
            extra_diff_id = f"sha256:{_sha256(extra_uncompressed)}"

            extra_a = tmp / "run-a/extra-layer.tar"
            extra_a.parent.mkdir()
            extra_a.write_bytes(extra_uncompressed)

            # Second run uses a differently named gzipped extra layer to prove compression determinism.
            extra_b = tmp / "run-b/renamed-layer.tar.gz"
            extra_b.parent.mkdir()
            extra_b.write_bytes(_gzip_bytes(extra_uncompressed, mtime=999999))

            out_a = tmp / "out-a/image.tar"
            out_b = tmp / "out-b/image.tar"
            target_ref = "registry.apps.jseba.dev/production/sebalabs/homelab/homelab-ci:sha-abcdef012345"

            for extra_path, out_path in ((extra_a, out_a), (extra_b, out_b)):
                res = subprocess.run(
                    [sys.executable, str(SCRIPT), str(base_tar), str(extra_path), str(out_path), target_ref],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

            # Bit-for-bit identical output tarballs across independent runs and input compressions.
            self.assertEqual(out_a.read_bytes(), out_b.read_bytes())

            with tarfile.open(out_a, mode="r:") as tf:
                members = tf.getmembers()
                names = [m.name for m in members]
                self.assertEqual(names, sorted(names))
                self.assertNotIn(old_config_name, names)
                for m in members:
                    self.assertEqual(m.mtime, 0, m.name)
                    self.assertEqual(m.uid, 0, m.name)
                    self.assertEqual(m.gid, 0, m.name)
                    self.assertEqual(m.uname, "", m.name)
                    self.assertEqual(m.gname, "", m.name)

                manifest = json.loads(tf.extractfile("manifest.json").read().decode("utf-8"))
                self.assertEqual(len(manifest), 1)
                entry = manifest[0]
                self.assertEqual(entry["RepoTags"], [target_ref])
                self.assertEqual(len(entry["Layers"]), 2)

                new_config_bytes = tf.extractfile(entry["Config"]).read()
                self.assertEqual(entry["Config"], f"{_sha256(new_config_bytes)}.json")
                cfg = json.loads(new_config_bytes.decode("utf-8"))
                self.assertEqual(cfg["rootfs"]["diff_ids"], [base_diff_id, extra_diff_id])
                self.assertEqual(len(cfg["history"]), 2)
                self.assertEqual(cfg["history"][1]["created_by"], "scripts/append-oci-layer.py")
                self.assertEqual(cfg["history"][1]["created"], "2026-12-26T00:00:00Z")

                appended_gz = tf.extractfile(entry["Layers"][1]).read()
                self.assertEqual(entry["Layers"][1], f"{_sha256(appended_gz)}.tar.gz")
                self.assertEqual(gzip.decompress(appended_gz), extra_uncompressed)

            if shutil.which("crane"):
                val = subprocess.run(
                    ["crane", "validate", "--tarball", str(out_a)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(val.returncode, 0, f"crane validate failed:\n{val.stdout}\n{val.stderr}")

    def test_preserves_and_extends_layer_sources_when_present(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            base_tar = tmp / "base-with-sources.tar"
            base_diff_id, _ = _write_synthetic_base_tar(base_tar, include_layer_sources=True)

            extra_uncompressed = _make_tar_bytes({"usr/local/bin/atlantis": b"#!/bin/sh\necho atlantis\n"})
            extra_diff_id = f"sha256:{_sha256(extra_uncompressed)}"
            extra_tar = tmp / "extra.tar"
            extra_tar.write_bytes(extra_uncompressed)

            out_tar = tmp / "image.tar"
            target_ref = "registry.apps.jseba.dev/production/sebalabs/homelab/atlantis:pr-test"
            res = subprocess.run(
                [sys.executable, str(SCRIPT), str(base_tar), str(extra_tar), str(out_tar), target_ref],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

            with tarfile.open(out_tar, mode="r:") as tf:
                entry = json.loads(tf.extractfile("manifest.json").read().decode("utf-8"))[0]
                self.assertIn("LayerSources", entry)
                self.assertEqual(set(entry["LayerSources"].keys()), {base_diff_id, extra_diff_id})
                new_desc = entry["LayerSources"][extra_diff_id]
                self.assertEqual(new_desc["mediaType"], "application/vnd.oci.image.layer.v1.tar+gzip")
                appended_gz = tf.extractfile(entry["Layers"][1]).read()
                self.assertEqual(new_desc["size"], len(appended_gz))
                self.assertEqual(new_desc["digest"], f"sha256:{_sha256(appended_gz)}")

            if shutil.which("crane"):
                val = subprocess.run(
                    ["crane", "validate", "--tarball", str(out_tar)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(val.returncode, 0, f"crane validate failed:\n{val.stdout}\n{val.stderr}")

    def test_rejects_invalid_inputs_fail_closed(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            tmp = Path(tmpdir)
            base_tar = tmp / "base.tar"
            _write_synthetic_base_tar(base_tar)

            empty_extra = tmp / "empty.tar"
            empty_extra.write_bytes(b"")
            res_empty = subprocess.run(
                [sys.executable, str(SCRIPT), str(base_tar), str(empty_extra), str(tmp / "out.tar"), "repo/img:tag"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_empty.returncode, 0)

            not_a_tar = tmp / "bogus.tar"
            not_a_tar.write_bytes(b"not a tar archive")
            res_bogus = subprocess.run(
                [sys.executable, str(SCRIPT), str(base_tar), str(not_a_tar), str(tmp / "out.tar"), "repo/img:tag"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_bogus.returncode, 0)

            good_extra = tmp / "good.tar"
            good_extra.write_bytes(_make_tar_bytes({"usr/local/bin/tool": b"ok"}))
            res_untagged = subprocess.run(
                [sys.executable, str(SCRIPT), str(base_tar), str(good_extra), str(tmp / "out.tar"), "repo/img-no-tag"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_untagged.returncode, 0)

    def test_toolchain_build_helper_assembles_offline_without_staging_tags_or_delete(self):
        res_bash = subprocess.run(["bash", "-n", str(BUILD_SH)], capture_output=True, text=True, timeout=5)
        self.assertEqual(res_bash.returncode, 0, res_bash.stderr)
        text = BUILD_SH.read_text(encoding="utf-8")
        self.assertIn("scripts/append-oci-layer.py", text)
        self.assertIn("crane validate --tarball", text)
        self.assertIn('crane push "${TMPD}/image.tar" "${IMAGE_REF}"', text)
        for forbidden in ("crane append", "crane delete", "-wolfi-base"):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: MIT
"""Mocked hermetic unit tests for v0.2.0 upgrades.

Covers:
- `doctor` hcloud semantic version parsing and security-floor (v1.70.2
  CVE-2026-111943) / recommended (v1.72.0+, latest verified v1.72.1) warnings
  without breaking offline readiness.
- Offline and preflight guards for retired `debian-11` (2026-11-30) and
  deprecation warnings for `fedora-43` (2026-11-12).
- Safe read-only `images`, `snapshots`, and `backups` inventory commands.
- `routes.json` and `docs/CLI-CONTRACT.json` machine-discoverability parity.

No live network or cloud calls; all subprocess and runner layers are mocked.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from legends_hetzner import __version__ as VERSION
from legends_hetzner import cli, doctor, hcloud, inventory, radar, servers

ROOT = Path(__file__).resolve().parent.parent


def _auth_token() -> hcloud.Auth:
    return hcloud.Auth(context=None, token_present=True, source="token")


class TestDoctorSecurityFloor(unittest.TestCase):
    """MOCKED hcloud subprocess: version parsing and non-fatal upgrade warnings."""

    def test_parse_hcloud_version_variants(self):
        self.assertEqual(doctor.parse_hcloud_version("hcloud 1.61.0\n"), (1, 61, 0, None))
        self.assertEqual(doctor.parse_hcloud_version("hcloud 1.70.2"), (1, 70, 2, None))
        self.assertEqual(doctor.parse_hcloud_version("hcloud v1.72.1"), (1, 72, 1, None))
        self.assertEqual(
            doctor.parse_hcloud_version("hcloud 1.70.2-rc1 (commit abc123)"),
            (1, 70, 2, "rc1"),
        )
        self.assertEqual(
            doctor.parse_hcloud_version("hcloud 1.72.1+build.9"),
            (1, 72, 1, None),
        )
        self.assertIsNone(doctor.parse_hcloud_version("hcloud dev"))
        self.assertIsNone(doctor.parse_hcloud_version("ok"))
        self.assertIsNone(doctor.parse_hcloud_version(""))
        self.assertIsNone(doctor.parse_hcloud_version(None))

    def test_parse_hcloud_version_path_prefix_and_redaction(self):
        # F-08: anchored hcloud version beats version-shaped directory prefixes
        win_path = "C:" + "\\" + "Program Files" + "\\" + "hcloud-1.60.0" + "\\" + "hcloud.exe version 1.72.1"
        self.assertEqual(
            doctor.parse_hcloud_version(win_path),
            (1, 72, 1, None),
        )
        self.assertEqual(
            doctor.parse_hcloud_version("/opt/hcloud-1.72.1/bin/hcloud 1.61.0"),
            (1, 61, 0, None),
        )
        self.assertEqual(doctor.parse_hcloud_version("1.72.1"), (1, 72, 1, None))

        # F-03: doctor.offline() and doctor.live() redact secrets in version output and errors
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-doc-secret-999"}, clear=False), \
                patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                patch.object(doctor, "run", return_value="hcloud dev Authorization: Basic dXNlcjpwYXNz tok-doc-secret-999\n"):
            rep = doctor.offline()
        blob = json.dumps(rep)
        self.assertNotIn("dXNlcjpwYXNz", blob)
        self.assertNotIn("tok-doc-secret-999", blob)
        self.assertIn("[REDACTED]", rep["hcloud_version"])
        self.assertEqual(rep["warnings"][0]["code"], "HCLOUD_VERSION_UNPARSED")

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-doc-err-888"}, clear=False), \
                patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                patch.object(doctor, "run", side_effect=hcloud.HCloudError("HCLOUD_EXIT", "failed token=leak_off_1")):
            rep_err = doctor.offline()
        self.assertNotIn("leak_off_1", json.dumps(rep_err))

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-doc-live-777"}, clear=False), \
                patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                patch.object(doctor, "run", return_value="hcloud 1.72.1\n"), \
                patch.object(
                    doctor, "run_json",
                    side_effect=hcloud.HCloudError("HCLOUD_EXIT", "Authorization: Basic bGl2ZV9sZWFr", stderr="secret=stderr_leak"),
                ):
            rep_live = doctor.live(_auth_token())
        live_blob = json.dumps(rep_live)
        self.assertNotIn("bGl2ZV9sZWFr", live_blob)
        self.assertNotIn("stderr_leak", live_blob)

    def test_below_security_floor_warns_without_breaking_offline_readiness(self):
        for raw, expected_detected in (
            ("hcloud 1.61.0\n", "1.61.0"),
            ("hcloud 1.70.1\n", "1.70.1"),
            ("hcloud 1.70.2-rc1\n", "1.70.2-rc1"),
        ):
            with self.subTest(raw=raw):
                with patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                        patch.object(doctor, "run", return_value=raw):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main(["doctor"])
                self.assertEqual(rc, 0)
                report = json.loads(buf.getvalue())
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["hcloud_version_parsed"], expected_detected)
                vc = report["hcloud_version_check"]
                self.assertEqual(vc["status"], "below_security_floor")
                self.assertFalse(vc["meets_security_floor"])
                self.assertFalse(vc["meets_recommended"])
                self.assertEqual(vc["security_floor"], "1.70.2")
                self.assertEqual(vc["security_advisory"], "CVE-2026-111943")
                self.assertEqual(len(report["warnings"]), 1)
                self.assertEqual(report["warnings"][0]["code"], "HCLOUD_SECURITY_FLOOR")
                self.assertIn("CVE-2026-111943", report["warnings"][0]["message"])

    def test_between_security_floor_and_recommended_warns_update(self):
        for raw, expected_detected in (
            ("hcloud 1.70.2\n", "1.70.2"),
            ("hcloud 1.71.0\n", "1.71.0"),
        ):
            with self.subTest(raw=raw):
                with patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                        patch.object(doctor, "run", return_value=raw):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main(["doctor"])
                self.assertEqual(rc, 0)
                report = json.loads(buf.getvalue())
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["hcloud_version_parsed"], expected_detected)
                vc = report["hcloud_version_check"]
                self.assertEqual(vc["status"], "below_recommended")
                self.assertTrue(vc["meets_security_floor"])
                self.assertFalse(vc["meets_recommended"])
                self.assertEqual(len(report["warnings"]), 1)
                self.assertEqual(report["warnings"][0]["code"], "HCLOUD_UPDATE_RECOMMENDED")
                self.assertIn("1.72.1", report["warnings"][0]["message"])

    def test_recommended_and_latest_versions_have_no_warnings(self):
        for raw, expected_detected in (
            ("hcloud 1.72.0\n", "1.72.0"),
            ("hcloud v1.72.1\n", "1.72.1"),
            ("hcloud 1.73.0\n", "1.73.0"),
        ):
            with self.subTest(raw=raw):
                with patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                        patch.object(doctor, "run", return_value=raw):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli.main(["doctor"])
                self.assertEqual(rc, 0)
                report = json.loads(buf.getvalue())
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["warnings"], [])
                vc = report["hcloud_version_check"]
                self.assertEqual(vc["status"], "ok")
                self.assertEqual(vc["detected"], expected_detected)
                self.assertTrue(vc["meets_security_floor"])
                self.assertTrue(vc["meets_recommended"])

    def test_unparsed_version_warns_without_breaking_offline_readiness(self):
        with patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                patch.object(doctor, "run", return_value="hcloud dev\n"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["doctor"])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["hcloud_version_check"]["status"], "unparsed")
        self.assertEqual(report["warnings"][0]["code"], "HCLOUD_VERSION_UNPARSED")

    def test_doctor_live_preserves_security_floor_warning_and_passes(self):
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "fake-token-12345"}, clear=False), \
                patch.object(doctor, "which_hcloud", return_value="/usr/bin/hcloud"), \
                patch.object(doctor, "run", return_value="hcloud 1.61.0\n"), \
                patch.object(doctor, "run_json", return_value=[{"id": 1, "name": "fsn1"}]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["doctor", "--live"])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertTrue(report["live_ok"])
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"][0]["code"], "HCLOUD_SECURITY_FLOOR")


class TestDebian11AndImageLifecycleGuard(unittest.TestCase):
    """MOCKED tests for retired debian-11 guard and deprecated fedora-43 warning."""

    def test_server_plan_blocks_debian_11_name_and_retired_ids(self):
        for bad_img in ("debian-11", "DEBIAN-11", "45557056", "103907373"):
            with self.subTest(image=bad_img):
                with self.assertRaises(servers.PlanError) as ctx:
                    servers.create_plan("web-1", "cx43", "fsn1", bad_img, ["key-a"])
                self.assertEqual(ctx.exception.code, "IMAGE_UNAVAILABLE")
                self.assertIn("2026-11-30", str(ctx.exception))

                with tempfile.TemporaryDirectory() as tmp:
                    out_file = Path(tmp) / "plan.json"
                    err = io.StringIO()
                    with redirect_stderr(err):
                        rc = cli.main([
                            "server", "plan",
                            "--name", "web-1",
                            "--type", "cx43",
                            "--location", "fsn1",
                            "--image", bad_img,
                            "--ssh-key", "key-a",
                            "--out", str(out_file),
                        ])
                    self.assertEqual(rc, cli.EXIT_USAGE)
                    self.assertIn("IMAGE_UNAVAILABLE", err.getvalue())
                    self.assertIn("2026-11-30", err.getvalue())
                    self.assertFalse(out_file.exists())

    def test_server_plan_warns_on_deprecated_fedora_43_and_keeps_canonical_hash(self):
        for img_arg, server_type in (
            ("fedora-43", "cx43"),
            ("FEDORA-43", "cx43"),
            ("342035601", "cx43"),
            ("342035605", "cax11"),
        ):
            with self.subTest(image=img_arg):
                with tempfile.TemporaryDirectory() as tmp:
                    out_file = Path(tmp) / "plan.json"
                    out = io.StringIO()
                    err = io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        rc = cli.main([
                            "server", "plan",
                            "--name", "fed-1",
                            "--type", server_type,
                            "--location", "fsn1",
                            "--image", img_arg,
                            "--ssh-key", "key-a",
                            "--out", str(out_file),
                        ])
                    self.assertEqual(rc, 0)
                    res = json.loads(out.getvalue())
                    self.assertTrue(res["ok"])
                    self.assertEqual(len(res["warnings"]), 1)
                    self.assertEqual(res["warnings"][0]["code"], "IMAGE_DEPRECATED")
                    self.assertEqual(res["warnings"][0]["unavailable_after"], "2027-02-09")
                    self.assertIn("2027-02-09", res["warnings"][0]["reason"])
                    self.assertNotIn("2027-02-12", res["warnings"][0]["reason"])
                    self.assertIn("IMAGE_DEPRECATED", err.getvalue())
                    saved = json.loads(out_file.read_text(encoding="utf-8"))
                    canon = json.dumps(saved["plan"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    expected_hash = "sha256:" + hashlib.sha256(canon.encode("utf-8")).hexdigest()
                    self.assertEqual(saved["plan_hash"], expected_hash)

    def test_preflight_create_and_snipe_block_existing_debian_11_plan(self):
        # Craft a legacy/synthetic plan containing debian-11 and test against a
        # stale catalog that omitted deprecation metadata.
        for bad_img, img_id in (("debian-11", 45557056), ("45557056", 45557056), ("103907373", 103907373)):
            with self.subTest(image=bad_img):
                base = servers.create_plan("web-1", "cx43", "fsn1", "ubuntu-24.04", ["key-a"])
                base["plan"]["image"] = bad_img
                base["plan_hash"] = servers.plan_hash_of(base["plan"])

                def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                    key = " ".join(argv[:2])
                    if key == "server list":
                        return []
                    if key == "server-type list":
                        return [{
                            "id": 103, "name": "cx43", "architecture": "x86",
                            "locations": [{"location": "fsn1", "available": True, "deprecation": None}],
                        }]
                    if key == "location list":
                        return [{"id": 1, "name": "fsn1"}]
                    if key == "image list":
                        return [{
                            "id": img_id, "name": "debian-11", "architecture": "x86",
                            "deprecation": None,
                        }]
                    if key == "ssh-key list":
                        return [{"id": 1, "name": "key-a"}]
                    raise AssertionError(f"unexpected {argv}")

                flight = servers.preflight(base["plan"], _auth_token(), runner_json=fake_json)
                self.assertFalse(flight["passed"])
                by_name = {c["check"]: c for c in flight["checks"]}
                self.assertFalse(by_name["image_not_deprecated"]["ok"])
                self.assertIn("2026-11-30", by_name["image_not_deprecated"]["detail"])
                self.assertTrue(any(w["code"] == "IMAGE_UNAVAILABLE" for w in flight["warnings"]))

                with tempfile.TemporaryDirectory() as tmp:
                    plan_file = str(Path(tmp) / "legacy-debian11.json")
                    servers.write_plan_file(base, plan_file)
                    writes: list = []

                    def explode_create(argv, auth, timeout=None, hcloud_bin="hcloud"):
                        writes.append(argv)
                        raise AssertionError("create must never run for retired debian-11")

                    with self.assertRaises(servers.PreflightBlocked):
                        servers.create_from_plan(
                            plan_file, base["plan_hash"], True, False, None, 24,
                            _auth_token(), runner_json=fake_json, runner=explode_create,
                        )
                    with self.assertRaises(servers.PreflightBlocked):
                        radar.snipe_from_plan(
                            plan_file, base["plan_hash"], True, False, None, 24,
                            _auth_token(), interval=30, jitter=0, max_polls=3,
                            runner_json=fake_json, runner=explode_create,
                            sleep_fn=lambda _: (_ for _ in ()).throw(AssertionError("should fail fast")),
                        )
                    self.assertEqual(writes, [])

    def test_preflight_post_nov2_deprecation_dict_without_boolean(self):
        for img_name, img_id, expect_warning in (
            ("fedora-43", 342035601, True),
            ("legacy-os-1", 999001, False),
        ):
            with self.subTest(image=img_name):
                payload = servers.create_plan("web-1", "cx43", "fsn1", img_name, ["key-a"])["plan"]

                def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                    key = " ".join(argv[:2])
                    if key == "server list":
                        return []
                    if key == "server-type list":
                        return [{
                            "id": 103, "name": "cx43", "architecture": "x86",
                            "locations": [{"location": "fsn1", "available": True, "deprecation": None}],
                        }]
                    if key == "location list":
                        return [{"id": 1, "name": "fsn1"}]
                    if key == "image list":
                        # Post-2026-11-02 shape: no legacy "deprecated" boolean key at all.
                        return [{
                            "id": img_id,
                            "name": img_name,
                            "architecture": "x86",
                            "deprecation": {
                                "announced": "2026-11-12T00:00:00Z",
                                "unavailable_after": "2027-02-09T00:00:00Z",
                            },
                        }]
                    if key == "ssh-key list":
                        return [{"id": 1, "name": "key-a"}]
                    raise AssertionError(f"unexpected {argv}")

                flight = servers.preflight(payload, _auth_token(), runner_json=fake_json)
                self.assertFalse(flight["passed"])
                by_name = {c["check"]: c for c in flight["checks"]}
                self.assertFalse(by_name["image_not_deprecated"]["ok"])
                if expect_warning:
                    self.assertTrue(any(w["code"] == "IMAGE_DEPRECATED" for w in flight["warnings"]))


class TestReadOnlyImagesSnapshotsBackups(unittest.TestCase):
    """MOCKED tests for read-only images, snapshots, and backups inventory."""

    def test_requires_auth_before_subprocess(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            with patch.object(inventory, "run_json", side_effect=AssertionError("spawn")):
                for argv in (["images"], ["images", "--type", "snapshot"], ["snapshots"], ["backups"]):
                    with self.subTest(argv=argv):
                        err = io.StringIO()
                        with redirect_stderr(err):
                            rc = cli.main(argv)
                        self.assertEqual(rc, cli.EXIT_AUTH)
                        self.assertIn("AUTH_MISSING", err.getvalue())

    def test_snapshots_argv_redaction_and_summary(self):
        seen: list[list[str]] = []
        secret = "tok-snap-secret-998877"

        def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
            seen.append(list(argv))
            return [
                {
                    "id": 501,
                    "type": "snapshot",
                    "description": f"pre-upgrade {secret}",
                    "architecture": "x86",
                    "image_size": 2.345,
                    "deprecation": None,
                },
                {
                    "id": 502,
                    "type": "snapshot",
                    "description": "legacy snapshot",
                    "architecture": "x86",
                    "image_size": 1.5,
                    "deprecation": {"announced": "2026-10-01"},
                },
            ]

        with patch.dict(os.environ, {"HCLOUD_TOKEN": secret}, clear=False), \
                patch.object(inventory, "run_json", side_effect=fake_json):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["snapshots", "--arch", "x86"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["image", "list", "--type", "snapshot", "--architecture", "x86", "-o", "json"]])
        raw_out = buf.getvalue()
        self.assertNotIn(secret, raw_out)
        data = json.loads(raw_out)
        self.assertTrue(data["read_only"])
        self.assertEqual(data["type"], "snapshot")
        self.assertEqual(data["architecture"], "x86")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["summary"]["by_type"], {"snapshot": 2})
        self.assertAlmostEqual(data["summary"]["total_image_size_gb"], 3.845, places=4)
        self.assertEqual(data["summary"]["deprecated_count"], 1)

    def test_backups_argv_redaction_and_summary(self):
        seen: list[list[str]] = []
        secret = "tok-backup-secret-112233"

        def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
            seen.append(list(argv))
            return [
                {
                    "id": 701,
                    "type": "backup",
                    "description": f"daily backup token={secret}",
                    "architecture": "arm",
                    "image_size": 4.25,
                    "deprecation": None,
                },
            ]

        with patch.dict(os.environ, {"HCLOUD_TOKEN": secret}, clear=False), \
                patch.object(inventory, "run_json", side_effect=fake_json):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["backups"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["image", "list", "--type", "backup", "-o", "json"]])
        raw_out = buf.getvalue()
        self.assertNotIn(secret, raw_out)
        data = json.loads(raw_out)
        self.assertTrue(data["read_only"])
        self.assertEqual(data["type"], "backup")
        self.assertEqual(data["count"], 1)
        self.assertEqual(len(data["backups"]), 1)
        self.assertEqual(data["summary"]["by_type"], {"backup": 1})
        self.assertAlmostEqual(data["summary"]["total_image_size_gb"], 4.25, places=4)
        self.assertEqual(data["summary"]["deprecated_count"], 0)

    def test_images_filters_validation_and_malformed_json(self):
        seen: list[list[str]] = []

        def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
            seen.append(list(argv))
            return [
                {"id": 1, "type": "system", "name": "fedora-45", "image_size": None, "deprecation": None},
                {"id": 2, "type": "snapshot", "name": None, "image_size": 1.25, "deprecation": None},
            ]

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-img-123"}, clear=False), \
                patch.object(inventory, "run_json", side_effect=fake_json):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["images"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["count"], 2)
            self.assertEqual(data["summary"]["by_type"], {"snapshot": 1, "system": 1})
            self.assertAlmostEqual(data["summary"]["total_image_size_gb"], 1.25, places=4)

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli.main(["images", "--type", "backup", "--arch", "arm"])
            self.assertEqual(rc2, 0)
        self.assertEqual(seen[0], ["image", "list", "-o", "json"])
        self.assertEqual(seen[1], ["image", "list", "--type", "backup", "--architecture", "arm", "-o", "json"])

        # Direct API validation rejects bogus type/arch before calling runner
        with self.assertRaises(ValueError):
            inventory.inventory_images(_auth_token(), image_type="invalid")
        with self.assertRaises(ValueError):
            inventory.inventory_images(_auth_token(), arch="riscv")

        # Malformed non-list JSON fails HCLOUD_BAD_JSON (never false empty)
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-img-123"}, clear=False), \
                patch.object(inventory, "run_json", return_value={"unexpected": 1}):
            err = io.StringIO()
            with redirect_stderr(err):
                rc_bad = cli.main(["snapshots"])
        self.assertEqual(rc_bad, cli.EXIT_GENERAL)
        self.assertIn("HCLOUD_BAD_JSON", err.getvalue())

    def test_context_mode_images_hcloud_161_detects_fedora_43_deprecation(self):
        # F-05: In --context mode on hcloud 1.61.0 (no REST enrichment and no "deprecation" key),
        # inventory.images still detects fedora-43 deprecation and flags deprecation_field_present=False.
        def fake_161_images(argv, auth, timeout=None, hcloud_bin="hcloud"):
            return [
                {"id": 342035601, "name": "fedora-43", "type": "system", "architecture": "x86", "image_size": None, "deprecated": None},
                {"id": 463322880, "name": "fedora-45", "type": "system", "architecture": "x86", "image_size": None, "deprecated": None},
            ]

        env_clean = {k: v for k, v in os.environ.items() if k != "HCLOUD_TOKEN"}
        with patch.dict(os.environ, env_clean, clear=True), \
                patch.object(inventory, "run_json", side_effect=fake_161_images):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["--context", "proj-a", "images", "--type", "system", "--arch", "x86"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["deprecated_count"], 1)
        self.assertFalse(data["summary"]["deprecation_field_present"])

        # By numeric ID alone when name is absent
        self.assertTrue(inventory._image_is_deprecated({"id": 342035605, "name": None, "deprecated": None}))
        # When "deprecation" field is present on all records, deprecation_field_present is True
        summary_modern = inventory._summarize_images([
            {"id": 463322880, "name": "fedora-45", "type": "system", "deprecation": None},
        ])
        self.assertTrue(summary_modern["deprecation_field_present"])
        self.assertEqual(summary_modern["deprecated_count"], 0)

    def test_leading_zero_image_ids_and_uppercase_selectors(self):
        # F-05: Leading-zero numeric IDs caught by check_image_lifecycle() and create_plan()
        for retired_id in ("045557056", "0045557056", "0103907373"):
            with self.subTest(retired_id=retired_id):
                notice = servers.check_image_lifecycle(retired_id)
                self.assertIsNotNone(notice)
                self.assertEqual(notice["code"], "IMAGE_UNAVAILABLE")
                with self.assertRaises(servers.PlanError) as ctx:
                    servers.create_plan("web-1", "cx23", "fsn1", retired_id, ["key-a"])
                self.assertEqual(ctx.exception.code, "IMAGE_UNAVAILABLE")

        for dep_id in ("0342035601", "0342035605"):
            with self.subTest(dep_id=dep_id):
                notice = servers.check_image_lifecycle(dep_id)
                self.assertIsNotNone(notice)
                self.assertEqual(notice["code"], "IMAGE_DEPRECATED")

        # F-05: Uppercase CX23 / FSN1 / UBUNTU-24.04 pass all 10 preflight checks and readback
        def fake_catalog(argv, auth, timeout=None, hcloud_bin="hcloud"):
            key = " ".join(argv[:2])
            if key == "server list":
                return []
            if key == "server-type list":
                return [{
                    "id": 101, "name": "cx23", "architecture": "x86",
                    "locations": [{"id": 1, "name": "fsn1", "available": True, "deprecation": None}],
                }]
            if key == "location list":
                return [{"id": 1, "name": "fsn1"}]
            if key == "image list":
                return [
                    {"id": 10, "name": "ubuntu-24.04", "architecture": "x86", "deprecation": None},
                    {"id": 342035601, "name": "fedora-43", "architecture": "x86", "deprecated": None},
                ]
            if key == "ssh-key list":
                return [{"id": 4242, "name": "key-a"}]
            if key == "server describe":
                return {
                    "id": 77, "name": "web-up",
                    "server_type": {"id": 101, "name": "cx23"},
                    "location": {"id": 1, "name": "fsn1"},
                    "image": {"id": 10, "name": "ubuntu-24.04"},
                }
            raise AssertionError(f"unexpected {argv}")

        plan_upper = servers.create_plan("web-up", "CX23", "FSN1", "UBUNTU-24.04", ["key-a"])["plan"]
        pf_upper = servers.preflight(plan_upper, _auth_token(), runner_json=fake_catalog)
        self.assertTrue(pf_upper["passed"], pf_upper["failures"])
        rb_upper = servers._readback(
            "77", _auth_token(), "hcloud", 10, fake_catalog,
            expected_id=77, expected_name="web-up", payload=plan_upper,
        )
        self.assertTrue(rb_upper["found"], rb_upper)

        # Leading-zero numeric selectors for type/location/image/ssh-key pass
        plan_zeros = servers.create_plan("web-up", "0101", "01", "010", ["04242"])["plan"]
        pf_zeros = servers.preflight(plan_zeros, _auth_token(), runner_json=fake_catalog)
        self.assertTrue(pf_zeros["passed"], pf_zeros["failures"])

        # Uppercase FEDORA-43 passes image_exists + arch_compatible, failing only image_not_deprecated
        plan_fed = servers.create_plan("web-fed", "CX23", "FSN1", "FEDORA-43", ["key-a"])["plan"]
        pf_fed = servers.preflight(plan_fed, _auth_token(), runner_json=fake_catalog)
        self.assertFalse(pf_fed["passed"])
        self.assertEqual([f["check"] for f in pf_fed["failures"]], ["image_not_deprecated"])

        # SSH key names remain case-sensitive exact match
        plan_bad_key = servers.create_plan("web-key", "CX23", "FSN1", "UBUNTU-24.04", ["KEY-A"])["plan"]
        pf_bad_key = servers.preflight(plan_bad_key, _auth_token(), runner_json=fake_catalog)
        self.assertFalse(pf_bad_key["passed"])
        self.assertEqual([f["check"] for f in pf_bad_key["failures"]], ["ssh_keys_exist"])


class TestHcloud161ImageEnrichmentAndPreflightRegression(unittest.TestCase):
    """Hermetic regressions simulating hcloud 1.61.0 (no image.deprecation key)."""

    @staticmethod
    def _fake_rest_resp(payload: dict):
        body = json.dumps(payload).encode("utf-8")

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return body if n < 0 else body[:n]

        return _Resp()

    @staticmethod
    def _fake_opener_obj(fn):
        class _Opener:
            def open(self, req, timeout=None):
                return fn(req, timeout=timeout)

        return _Opener()

    def test_enrich_images_via_rest_paginates_filters_and_merges_by_id(self):
        # Exact hcloud 1.61.0 shape: legacy "deprecated": null and NO "deprecation" key.
        cli_items = [
            {"id": 342035601, "name": "fedora-43", "type": "system", "architecture": "x86", "deprecated": None},
            {"id": 463322880, "name": "fedora-45", "type": "system", "architecture": "x86", "deprecated": None},
        ]
        seen_urls: list[str] = []
        seen_auth: list[str] = []

        def fake_open(req, timeout=10):
            seen_urls.append(req.full_url)
            seen_auth.append(req.get_header("Authorization") or "")
            if "page=1" in req.full_url:
                return self._fake_rest_resp({
                    "images": [
                        {"id": 463322880, "name": "fedora-45", "deprecation": None},
                    ],
                    "meta": {"pagination": {"page": 1, "next_page": 2}},
                })
            if "page=2" in req.full_url:
                return self._fake_rest_resp({
                    "images": [
                        {
                            "id": 342035601,
                            "name": "fedora-43",
                            "deprecation": {
                                "announced": "2026-11-12T00:00:00Z",
                                "unavailable_after": "2027-02-09T00:00:00Z",
                            },
                        },
                    ],
                    "meta": {"pagination": {"page": 2, "next_page": None}},
                })
            raise AssertionError(f"unexpected url {req.full_url}")

        secret = "tok-img-enrich-556677"
        with patch.dict(os.environ, {"HCLOUD_TOKEN": secret}, clear=False):
            enriched, did_enrich = hcloud.enrich_images_via_rest(
                cli_items,
                _auth_token(),
                timeout=10,
                opener=fake_open,
                image_type="system",
                architecture="x86",
            )
        self.assertTrue(did_enrich)
        self.assertEqual(
            seen_urls,
            [
                "https://api.hetzner.cloud/v1/images?include_deprecated=true&type=system&architecture=x86&per_page=50&page=1",
                "https://api.hetzner.cloud/v1/images?include_deprecated=true&type=system&architecture=x86&per_page=50&page=2",
            ],
        )
        self.assertEqual(seen_auth, [f"Bearer {secret}", f"Bearer {secret}"])
        fed43 = next(i for i in enriched if i["id"] == 342035601)
        fed45 = next(i for i in enriched if i["id"] == 463322880)
        self.assertEqual(fed43["deprecation"]["unavailable_after"], "2027-02-09T00:00:00Z")
        self.assertIn("deprecation", fed45)
        self.assertIsNone(fed45["deprecation"])

        # Already enriched (or hcloud >= 1.72) must skip REST completely.
        with patch.dict(os.environ, {"HCLOUD_TOKEN": secret}, clear=False):
            _, did_again = hcloud.enrich_images_via_rest(
                enriched,
                _auth_token(),
                timeout=10,
                opener=lambda req, timeout=10: (_ for _ in ()).throw(AssertionError("should not call REST")),
            )
        self.assertFalse(did_again)

    def test_enrich_images_via_rest_disabled_in_context_mode_and_fails_open(self):
        cli_items = [
            {"id": 342035601, "name": "fedora-43", "type": "system", "architecture": "x86", "deprecated": None},
        ]
        # Context mode must never call REST or scrape cli.toml (EDR rule).
        ctx_auth = hcloud.Auth(context="prod", token_present=False, source="context")
        _, did_ctx = hcloud.enrich_images_via_rest(
            cli_items,
            ctx_auth,
            timeout=5,
            opener=lambda req, timeout=5: (_ for _ in ()).throw(AssertionError("context must not call REST")),
        )
        self.assertFalse(did_ctx)
        self.assertNotIn("deprecation", cli_items[0])

        # Network disconnect fails open cleanly.
        def broken_open(req, timeout=5):
            raise http.client.RemoteDisconnected("closed")

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-failopen-123"}, clear=False):
            _, did_broken = hcloud.enrich_images_via_rest(
                cli_items, _auth_token(), timeout=5, opener=broken_open
            )
        self.assertFalse(did_broken)

        # Oversized REST payload fails open cleanly.
        class OversizedResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return b"x" * (hcloud._MAX_REST_BYTES + 1)

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-oversize-123"}, clear=False):
            _, did_big = hcloud.enrich_images_via_rest(
                cli_items, _auth_token(), timeout=5, opener=lambda req, timeout=5: OversizedResp()
            )
        self.assertFalse(did_big)

    def test_cli_images_snapshots_backups_enrich_hcloud_161_via_rest(self):
        secret = "tok-cli-img161-9988"
        rest_urls: list[str] = []

        def fake_hcloud_run(base_args, auth, timeout=None, hcloud_bin="hcloud"):
            if base_args[:2] != ["image", "list"]:
                raise AssertionError(f"unexpected hcloud call: {base_args}")
            if "snapshot" in base_args:
                return json.dumps([
                    {"id": 501, "type": "snapshot", "architecture": "x86", "image_size": 2.0, "deprecated": None},
                ])
            if "backup" in base_args:
                return json.dumps([
                    {"id": 701, "type": "backup", "architecture": "x86", "image_size": 5.5, "deprecated": None},
                ])
            return json.dumps([
                {"id": 342035601, "name": "fedora-43", "type": "system", "architecture": "x86", "image_size": None, "deprecated": None},
                {"id": 463322880, "name": "fedora-45", "type": "system", "architecture": "x86", "image_size": None, "deprecated": None},
            ])

        def fake_rest_open(req, timeout=None):
            rest_urls.append(req.full_url)
            if "type=snapshot" in req.full_url:
                return self._fake_rest_resp({
                    "images": [{"id": 501, "deprecation": {"announced": "2026-11-01T00:00:00Z"}}],
                    "meta": {"pagination": {"page": 1, "next_page": None}},
                })
            if "type=backup" in req.full_url:
                return self._fake_rest_resp({
                    "images": [{"id": 701, "deprecation": {"announced": "2026-11-05T00:00:00Z"}}],
                    "meta": {"pagination": {"page": 1, "next_page": None}},
                })
            return self._fake_rest_resp({
                "images": [
                    {
                        "id": 342035601,
                        "name": "fedora-43",
                        "deprecation": {
                            "announced": "2026-11-12T00:00:00Z",
                            "unavailable_after": "2027-02-09T00:00:00Z",
                        },
                    },
                    {"id": 463322880, "name": "fedora-45", "deprecation": None},
                ],
                "meta": {"pagination": {"page": 1, "next_page": None}},
            })

        with patch.dict(os.environ, {"HCLOUD_TOKEN": secret}, clear=False), \
                patch.object(hcloud, "run", side_effect=fake_hcloud_run), \
                patch.object(hcloud, "_default_rest_opener", return_value=self._fake_opener_obj(fake_rest_open)):
            buf_img = io.StringIO()
            with redirect_stdout(buf_img):
                rc_img = cli.main(["images", "--type", "system", "--arch", "x86"])
            self.assertEqual(rc_img, 0)
            self.assertNotIn(secret, buf_img.getvalue())
            img_data = json.loads(buf_img.getvalue())
            self.assertEqual(img_data["summary"]["deprecated_count"], 1)
            fed43 = next(i for i in img_data["images"] if i["id"] == 342035601)
            self.assertEqual(fed43["deprecation"]["unavailable_after"], "2027-02-09T00:00:00Z")

            buf_snap = io.StringIO()
            with redirect_stdout(buf_snap):
                rc_snap = cli.main(["snapshots", "--arch", "x86"])
            self.assertEqual(rc_snap, 0)
            snap_data = json.loads(buf_snap.getvalue())
            self.assertEqual(snap_data["summary"]["deprecated_count"], 1)

            buf_bak = io.StringIO()
            with redirect_stdout(buf_bak):
                rc_bak = cli.main(["backups"])
            self.assertEqual(rc_bak, 0)
            bak_data = json.loads(buf_bak.getvalue())
            self.assertEqual(bak_data["summary"]["deprecated_count"], 1)

        self.assertEqual(len(rest_urls), 3)
        self.assertIn("include_deprecated=true&type=system&architecture=x86", rest_urls[0])
        self.assertIn("include_deprecated=true&type=snapshot&architecture=x86", rest_urls[1])
        self.assertIn("include_deprecated=true&type=backup", rest_urls[2])

    def test_preflight_blocks_hcloud_161_token_mode_via_rest_enrichment(self):
        # Covers both fedora-43 and a non-hardcoded deprecated image ("legacy-os-9")
        # when hcloud 1.61.0 drops "deprecation" and emits only "deprecated": null.
        for img_name, img_id, allow_unavail in (
            ("fedora-43", 342035601, True),
            ("legacy-os-9", 888001, False),
        ):
            with self.subTest(image=img_name):
                rest_calls: list[str] = []

                def fake_hcloud_run(base_args, auth, timeout=None, hcloud_bin="hcloud"):
                    key = " ".join(base_args[:2])
                    if key == "server list":
                        return "[]"
                    if key == "server-type list":
                        return json.dumps([{
                            "id": 103, "name": "cx23", "architecture": "x86", "category": "cost_optimized",
                            "locations": [{"id": 1, "name": "fsn1", "available": not allow_unavail, "deprecation": None}],
                        }])
                    if key == "location list":
                        return json.dumps([{"id": 1, "name": "fsn1"}])
                    if key == "image list":
                        return json.dumps([
                            {"id": img_id, "name": img_name, "type": "system", "architecture": "x86", "deprecated": None},
                        ])
                    if key == "ssh-key list":
                        return json.dumps([{"id": 1, "name": "key-a"}])
                    raise AssertionError(f"unexpected {base_args}")

                def fake_rest_open(req, timeout=None):
                    rest_calls.append(req.full_url)
                    return self._fake_rest_resp({
                        "images": [{
                            "id": img_id,
                            "name": img_name,
                            "deprecation": {
                                "announced": "2026-11-12T00:00:00Z",
                                "unavailable_after": "2027-02-09T00:00:00Z",
                            },
                        }],
                        "meta": {"pagination": {"page": 1, "next_page": None}},
                    })

                with tempfile.TemporaryDirectory() as tmp:
                    plan_file = str(Path(tmp) / "plan.json")
                    plan_obj = servers.create_plan("web-1", "cx23", "fsn1", img_name, ["key-a"])
                    servers.write_plan_file(plan_obj, plan_file)
                    argv = ["server", "preflight", "--plan", plan_file]
                    if allow_unavail:
                        argv.append("--allow-unavailable")
                    with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-pf161-123"}, clear=False), \
                            patch.object(hcloud, "run", side_effect=fake_hcloud_run), \
                            patch.object(hcloud, "_default_rest_opener", return_value=self._fake_opener_obj(fake_rest_open)):
                        out = io.StringIO()
                        with redirect_stdout(out):
                            rc = cli.main(argv)
                    self.assertEqual(rc, cli.EXIT_PREFLIGHT)
                    res = json.loads(out.getvalue())
                    self.assertFalse(res["passed"])
                    by_name = {c["check"]: c for c in res["checks"]}
                    self.assertFalse(by_name["image_not_deprecated"]["ok"])
                    self.assertTrue(any("https://api.hetzner.cloud/v1/images?include_deprecated=true" in u for u in rest_calls))

    def test_preflight_blocks_fedora_43_and_numeric_ids_in_context_mode_on_hcloud_161(self):
        # Context mode forbids REST token scraping; DEPRECATED_SYSTEM_IMAGES still blocks
        # fedora-43 and its numeric IDs (342035601 x86, 342035605 arm) on hcloud 1.61.0.
        cases = (
            ("fedora-43", "cx23", "x86", 342035601),
            ("342035601", "cx23", "x86", 342035601),
            ("342035605", "cax11", "arm", 342035605),
        )
        for img_sel, st_name, arch, img_id in cases:
            with self.subTest(image=img_sel, server_type=st_name):
                def fake_hcloud_run(base_args, auth, timeout=None, hcloud_bin="hcloud"):
                    key = " ".join(base_args[:2])
                    if key == "server list":
                        return "[]"
                    if key == "server-type list":
                        return json.dumps([{
                            "id": 103, "name": st_name, "architecture": arch, "category": "cost_optimized",
                            "locations": [{"id": 1, "name": "fsn1", "available": True, "deprecation": None}],
                        }])
                    if key == "location list":
                        return json.dumps([{"id": 1, "name": "fsn1"}])
                    if key == "image list":
                        # hcloud 1.61.0 strips deprecation and emits deprecated: null
                        return json.dumps([
                            {"id": img_id, "name": "fedora-43", "type": "system", "architecture": arch, "deprecated": None},
                        ])
                    if key == "ssh-key list":
                        return json.dumps([{"id": 1, "name": "key-a"}])
                    raise AssertionError(f"unexpected {base_args}")

                with tempfile.TemporaryDirectory() as tmp:
                    plan_file = str(Path(tmp) / "ctx-plan.json")
                    plan_obj = servers.create_plan(
                        "ctx-fed43", st_name, "fsn1", img_sel, ["key-a"], planned_context="proj-a"
                    )
                    servers.write_plan_file(plan_obj, plan_file)
                    env_clean = {k: v for k, v in os.environ.items() if k != "HCLOUD_TOKEN"}
                    with patch.dict(os.environ, env_clean, clear=True), \
                            patch.object(hcloud, "run", side_effect=fake_hcloud_run), \
                            patch.object(
                                hcloud,
                                "_default_rest_opener",
                                side_effect=AssertionError("REST opener must never run in --context mode"),
                            ):
                        out = io.StringIO()
                        with redirect_stdout(out):
                            rc = cli.main(["--context", "proj-a", "server", "preflight", "--plan", plan_file])
                    self.assertEqual(rc, cli.EXIT_PREFLIGHT)
                    res = json.loads(out.getvalue())
                    self.assertFalse(res["passed"])
                    by_name = {c["check"]: c for c in res["checks"]}
                    self.assertFalse(by_name["image_not_deprecated"]["ok"])
                    self.assertIn("2027-02-09", by_name["image_not_deprecated"]["detail"])
                    self.assertEqual(len(res["warnings"]), 1)
                    self.assertEqual(res["warnings"][0]["code"], "IMAGE_DEPRECATED")

    def test_preflight_blocked_stderr_lists_fail_before_pass_in_create_and_snipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. server create blocked on location_available (1 FAIL, 9 PASS)
            plan_u24 = servers.create_plan("web-u24", "cx43", "fsn1", "ubuntu-24.04", ["key-a"])
            plan_u24_file = str(Path(tmp) / "u24.json")
            servers.write_plan_file(plan_u24, plan_u24_file)

            # 2. server snipe blocked on image_not_deprecated (1 FAIL, 9 PASS, aborts poll 1)
            plan_f43 = servers.create_plan("web-f43", "cx23", "fsn1", "fedora-43", ["key-a"])
            plan_f43_file = str(Path(tmp) / "f43.json")
            servers.write_plan_file(plan_f43, plan_f43_file)

            def fake_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                key = " ".join(argv[:2])
                if key == "server list":
                    return []
                if key == "server-type list":
                    return [
                        {
                            "id": 103, "name": "cx43", "architecture": "x86",
                            "locations": [{"location": "fsn1", "available": False, "deprecation": None}],
                        },
                        {
                            "id": 101, "name": "cx23", "architecture": "x86",
                            "locations": [{"location": "fsn1", "available": True, "deprecation": None}],
                        },
                    ]
                if key == "location list":
                    return [{"id": 1, "name": "fsn1"}]
                if key == "image list":
                    return [
                        {"id": 10, "name": "ubuntu-24.04", "architecture": "x86", "deprecation": None},
                        {"id": 342035601, "name": "fedora-43", "architecture": "x86", "deprecated": None},
                    ]
                if key == "ssh-key list":
                    return [{"id": 1, "name": "key-a"}]
                raise AssertionError(f"unexpected {argv}")

            with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-stderr-123"}, clear=False), \
                    patch.object(servers, "run_json", side_effect=fake_json):
                err_create = io.StringIO()
                with redirect_stderr(err_create):
                    rc_create = cli.main([
                        "server", "create",
                        "--plan", plan_u24_file,
                        "--plan-hash", plan_u24["plan_hash"],
                        "--approve", "--dry-run",
                    ])
                self.assertEqual(rc_create, cli.EXIT_PREFLIGHT)
                lines_c = err_create.getvalue().splitlines()
                self.assertTrue(lines_c[0].startswith("error [PREFLIGHT_BLOCKED]"))
                bullet_c = [ln for ln in lines_c[1:] if ln.startswith(" - ")]
                self.assertEqual(len(bullet_c), 10)
                self.assertTrue(bullet_c[0].startswith(" - [FAIL] location_available:"), bullet_c)
                self.assertTrue(all(ln.startswith(" - [PASS] ") for ln in bullet_c[1:]), bullet_c)

                err_snipe = io.StringIO()
                with patch.object(radar, "run_json", side_effect=fake_json), \
                        redirect_stderr(err_snipe):
                    rc_snipe = cli.main([
                        "server", "snipe",
                        "--plan", plan_f43_file,
                        "--plan-hash", plan_f43["plan_hash"],
                        "--approve", "--dry-run",
                        "--interval", "30", "--jitter", "0", "--max-polls", "1",
                    ])
                self.assertEqual(rc_snipe, cli.EXIT_PREFLIGHT)
                lines_s = err_snipe.getvalue().splitlines()
                self.assertTrue(lines_s[0].startswith("error [PREFLIGHT_BLOCKED]"))
                bullet_s = [ln for ln in lines_s[1:] if ln.startswith(" - ")]
                self.assertEqual(len(bullet_s), 10)
                self.assertTrue(bullet_s[0].startswith(" - [FAIL] image_not_deprecated:"), bullet_s)
                self.assertTrue(all(ln.startswith(" - [PASS] ") for ln in bullet_s[1:]), bullet_s)


class TestRoutesAndContractDiscoverability(unittest.TestCase):
    """Verify routes.json, docs/CLI-CONTRACT.json, and upstream pin parity."""

    def test_routes_json_and_contract_parity(self):
        routes_doc = json.loads((ROOT / "routes.json").read_text(encoding="utf-8"))
        contract = json.loads((ROOT / "docs" / "CLI-CONTRACT.json").read_text(encoding="utf-8"))

        self.assertEqual(routes_doc["schema"], "legends.routes/v1")
        self.assertEqual(routes_doc["module"], "legends-hetzner")
        self.assertEqual(routes_doc["version"], VERSION)
        self.assertEqual(contract["version"], VERSION)

        pins = routes_doc["upstream_pins"]
        self.assertEqual(pins["hcloud_latest_verified"], "v1.72.1")
        self.assertEqual(pins["hcloud_security_floor"], "v1.70.2")
        self.assertEqual(pins["hcloud_security_advisory"], "CVE-2026-111943")
        self.assertEqual(pins["hcloud_python_reference"], "v2.28.0")
        self.assertEqual(pins["api_changelog_url"], "https://docs.hetzner.cloud/changelog")

        self.assertIn("1.72.1", contract["runtime"]["hcloud_versions"])
        self.assertEqual(contract["runtime"]["hcloud_security_floor"], "1.70.2")

        route_cmds = [r["command"] for r in routes_doc["routes"]]
        for expected_prefix in (
            "doctor",
            "doctor --live",
            "resources",
            "inventory",
            "catalog",
            "images",
            "snapshots",
            "backups",
            "radar",
            "server plan",
            "server preflight",
            "server create",
            "server snipe",
        ):
            self.assertTrue(
                any(cmd == expected_prefix or cmd.startswith(expected_prefix + " ") for cmd in route_cmds),
                f"Missing route for {expected_prefix!r} in routes.json",
            )

        for route in routes_doc["routes"]:
            if route["read_only"]:
                self.assertEqual(route["cost_usd"], 0, route["command"])
            else:
                self.assertTrue(route.get("guards"), f"Write route missing guards: {route['command']}")

        for cmd_name in ("images", "snapshots", "backups"):
            self.assertIn(cmd_name, contract["commands"])
            self.assertIn("deprecation_field_present", contract["commands"][cmd_name]["output"])

        # F-09: contract key & smoke script parity
        self.assertIn("cto_strategy", contract["commands"]["radar"]["output"])
        self.assertIn("cloud_init_exists", contract["commands"]["resources"]["output"])
        self.assertIn("skills_cto_legends_exists", contract["commands"]["resources"]["output"])
        self.assertIn("user_data_sha256", contract["receipt"]["shape"])
        smoke_src = (ROOT / "scripts" / "smoke_installed_resources.py").read_text(encoding="utf-8")
        self.assertIn('report["routes_exists"] is True', smoke_src)
        wf_src = (ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
        self.assertIn('"routes_exists"', wf_src)

    def test_dead_rss_urls_removed_from_docs(self):
        for rel in (
            "docs/API-CHANGES.md",
            "docs/SOURCES.md",
            "knowledge/hetzner/vault/api-changes.md",
            "knowledge/hetzner/vault/sources.md",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("feed.rss", text, f"Stale feed.rss found in {rel}")
            self.assertIn("https://docs.hetzner.cloud/changelog", text, f"Missing canonical changelog URL in {rel}")


if __name__ == "__main__":
    unittest.main()

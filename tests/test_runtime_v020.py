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
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "plan.json"
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = cli.main([
                    "server", "plan",
                    "--name", "fed-1",
                    "--type", "cx43",
                    "--location", "fsn1",
                    "--image", "fedora-43",
                    "--ssh-key", "key-a",
                    "--out", str(out_file),
                ])
            self.assertEqual(rc, 0)
            res = json.loads(out.getvalue())
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["warnings"]), 1)
            self.assertEqual(res["warnings"][0]["code"], "IMAGE_DEPRECATED")
            self.assertIn("2027-02-12", res["warnings"][0]["reason"])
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
        payload = servers.create_plan("web-1", "cx43", "fsn1", "fedora-43", ["key-a"])["plan"]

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
                    "id": 999,
                    "name": "fedora-43",
                    "architecture": "x86",
                    "deprecation": {
                        "announced": "2026-11-12T00:00:00+00:00",
                        "unavailable_after": "2027-02-12T00:00:00+00:00",
                    },
                }]
            if key == "ssh-key list":
                return [{"id": 1, "name": "key-a"}]
            raise AssertionError(f"unexpected {argv}")

        flight = servers.preflight(payload, _auth_token(), runner_json=fake_json)
        self.assertFalse(flight["passed"])
        by_name = {c["check"]: c for c in flight["checks"]}
        self.assertFalse(by_name["image_not_deprecated"]["ok"])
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

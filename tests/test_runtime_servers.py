# SPDX-License-Identifier: MIT
"""Mocked tests: plans, current-schema preflight, dry-run, create honesty.

No live hcloud calls; runner_json/runner are fakes. Covers tamper/stale,
context binding, drift, location/arch/deprecation, receipt safety.
"""

import errno
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from legends_hetzner import hcloud as H
from legends_hetzner import servers as S


def _auth_token():
    return H.Auth(context=None, token_present=True, source="token")


def _auth_ctx(name="proj-a"):
    return H.Auth(context=name, token_present=False, source="context")


def _payload(**over):
    base = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04",
                         ["key-a"], planned_context=None)["plan"]
    base.update(over)
    return base


# Current-schema fixtures (post-Apr1 locations[], Nov2 deprecation objects).
def _type_ok():
    return {"id": 1, "name": "cx22", "architecture": "x86",
            "locations": [{"location": "fsn1", "available": True,
                           "recommended": True, "deprecation": None}]}


def _image_ok():
    return {"id": 10, "name": "ubuntu-24.04", "architecture": "x86",
            "deprecation": None}


def _fake_runner(mapping, calls=None):
    def run(argv, auth, timeout=None, hcloud_bin="hcloud"):
        if calls is not None:
            calls.append(list(argv))
        key = " ".join(argv[:2])
        if key == "server list":
            return list(mapping.get("servers", []))
        if key == "server-type list":
            return list(mapping.get("types", []))
        if key == "location list":
            return list(mapping.get("locations", []))
        if key == "image list":
            return list(mapping.get("images", []))
        if key == "ssh-key list":
            return list(mapping.get("keys", []))
        if key == "server describe":
            name = argv[-1] if "--" in argv else (argv[2] if len(argv) > 2 else "")
            for item in mapping.get("servers", []):
                if item.get("name") == name or str(item.get("id", "")) == name:
                    return {"name": item.get("name"), "id": item.get("id")}
            raise H.HCloudError("HCLOUD_EXIT", "not found", exit_code=1)
        raise AssertionError(f"unexpected argv {argv}")
    return run


def _good_mapping():
    return {"servers": [], "types": [_type_ok()],
            "locations": [{"name": "fsn1"}],
            "images": [_image_ok()], "keys": [{"name": "key-a"}]}


class PlanFileTest(unittest.TestCase):
    def test_plan_requires_ssh_key(self):
        with self.assertRaises(S.PlanError):
            S.create_plan("n", "t", "l", "i", [])

    def test_plan_user_data_digest_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            ud = Path(tmp) / "ud.yaml"
            ud.write_text("#cloud-config\npackages: []\n", encoding="utf-8")
            obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04",
                                ["key-a"], user_data_path=str(ud))
            self.assertTrue(obj["plan"]["user_data_sha256"].startswith("sha256:"))
            plan_file = str(Path(tmp) / "plan.json")
            S.write_plan_file(obj, plan_file)
            payload, h = S.load_plan(plan_file, obj["plan_hash"], 24)
            self.assertEqual(h, obj["plan_hash"])
            # Tamper with user-data content: digest mismatch.
            tampered = json.loads(Path(plan_file).read_text(encoding="utf-8"))
            tampered["plan"]["user_data"] = "#cloud-config\npackages: [x]\n"
            Path(plan_file).write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(S.PlanError) as ctx:
                S.load_plan(plan_file, obj["plan_hash"], 24)
            self.assertIn(ctx.exception.code, ("PLAN_TAMPERED", "PLAN_HASH_MISMATCH"))

    def test_plan_hash_mismatch_and_stale(self):
        obj = S.create_plan("web-1", "cx22", "fsn1", "img", ["k"])
        with tempfile.TemporaryDirectory() as tmp:
            plan_file = str(Path(tmp) / "p.json")
            S.write_plan_file(obj, plan_file)
            with self.assertRaises(S.PlanError) as ctx:
                S.load_plan(plan_file, "sha256:" + "0" * 64, 24)
            self.assertEqual(ctx.exception.code, "PLAN_HASH_MISMATCH")
            old = json.loads(Path(plan_file).read_text(encoding="utf-8"))
            old["plan"]["created_at"] = "2020-01-01T00:00:00Z"
            old["plan_hash"] = S.plan_hash_of(old["plan"])
            Path(plan_file).write_text(json.dumps(old), encoding="utf-8")
            with self.assertRaises(S.PlanError) as ctx2:
                S.load_plan(plan_file, old["plan_hash"], 24)
            self.assertEqual(ctx2.exception.code, "PLAN_STALE")

    def test_plan_refuses_overwrite(self):
        obj = S.create_plan("web-1", "cx22", "fsn1", "img", ["k"])
        with tempfile.TemporaryDirectory() as tmp:
            plan_file = str(Path(tmp) / "p.json")
            S.write_plan_file(obj, plan_file)
            with self.assertRaises(S.PlanError) as ctx:
                S.write_plan_file(obj, plan_file)
            self.assertEqual(ctx.exception.code, "PLAN_EXISTS")


class ContextBindingTest(unittest.TestCase):
    def test_bind_and_enforce(self):
        obj = S.create_plan("web-1", "cx22", "fsn1", "img", ["k"], planned_context="proj-a")
        self.assertEqual(obj["plan"]["planned_context"], "proj-a")
        S.enforce_planned_context(obj["plan"], _auth_ctx("proj-a"))
        with self.assertRaises(S.PlanError) as ctx:
            S.enforce_planned_context(obj["plan"], _auth_ctx("other"))
        self.assertEqual(ctx.exception.code, "PLAN_CONTEXT_MISMATCH")
        token_plan = S.create_plan("w", "t", "l", "i", ["k"])["plan"]
        with self.assertRaises(S.PlanError):
            S.enforce_planned_context(token_plan, _auth_ctx("proj-a"))


class PreflightTest(unittest.TestCase):
    def test_pass_current_schema(self):
        payload = _payload()
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(_good_mapping()))
        self.assertTrue(result["passed"], result)
        names = {c["check"] for c in result["checks"]}
        for want in ("location_supported", "location_available", "location_not_deprecated",
                     "image_not_deprecated", "arch_compatible"):
            self.assertIn(want, names)
        avail = next(c for c in result["checks"] if c["check"] == "location_available")
        self.assertIn("indication, not guarantee", avail["detail"])

    def test_failed_preflight_name_in_use(self):
        mapping = _good_mapping()
        mapping["servers"] = [{"name": "web-1"}]
        result = S.preflight(_payload(), _auth_token(), runner_json=_fake_runner(mapping))
        self.assertFalse(result["passed"])
        self.assertTrue(any(not c["ok"] and c["check"] == "name_available" for c in result["checks"]))

    def test_location_unsupported_and_arch_mismatch(self):
        mapping = _good_mapping()
        mapping["types"] = [{"id": 1, "name": "cx22", "architecture": "arm",
                             "locations": [{"location": "nbg1", "available": True,
                                            "deprecation": None}]}]
        result = S.preflight(_payload(), _auth_token(), runner_json=_fake_runner(mapping))
        self.assertFalse(result["passed"])
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertFalse(by_name["location_supported"]["ok"])
        self.assertFalse(by_name["arch_compatible"]["ok"])

    def test_deprecated_and_unavailable_rejected(self):
        mapping = _good_mapping()
        mapping["types"] = [{"id": 1, "name": "cx22", "architecture": "x86",
                             "locations": [{"location": "fsn1", "available": False,
                                            "deprecation": {"announced": "2026-01-01"}}]}]
        mapping["images"] = [{"id": 10, "name": "ubuntu-24.04", "architecture": "x86",
                              "deprecation": {"announced": "2026-01-01"}}]
        result = S.preflight(_payload(), _auth_token(), runner_json=_fake_runner(mapping))
        self.assertFalse(result["passed"])
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertFalse(by_name["location_available"]["ok"])
        self.assertFalse(by_name["location_not_deprecated"]["ok"])
        self.assertFalse(by_name["image_not_deprecated"]["ok"])

    def test_drift_missing_type_blocks(self):
        mapping = _good_mapping()
        mapping["types"] = []
        result = S.preflight(_payload(), _auth_token(), runner_json=_fake_runner(mapping))
        self.assertFalse(result["passed"])


class CreateHonestyTest(unittest.TestCase):
    def _write_plan(self, tmp, **over):
        obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
        if over:
            obj["plan"].update(over)
            obj["plan_hash"] = S.plan_hash_of(obj["plan"])
        plan_file = str(Path(tmp) / "plan.json")
        S.write_plan_file(obj, plan_file)
        return plan_file, obj["plan_hash"]

    def test_dry_run_makes_no_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, h = self._write_plan(tmp)
            write_calls: list = []

            def runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                write_calls.append(list(argv))
                raise AssertionError("write attempted during dry-run")

            receipt = S.create_from_plan(plan_file, h, True, True, None, 24,
                                         _auth_token(), runner_json=_fake_runner(_good_mapping()),
                                         runner=runner)
            self.assertEqual(receipt["status"], "dry_run")
            self.assertEqual(write_calls, [])

    def test_needs_approval_and_single_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, h = self._write_plan(tmp)
            with self.assertRaises(S.PlanError) as ctx:
                S.create_from_plan(plan_file, h, False, True, None, 24, _auth_token(),
                                   runner_json=_fake_runner(_good_mapping()))
            self.assertEqual(ctx.exception.code, "NEED_APPROVAL")
            calls: list = []

            def failing_runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                calls.append(list(argv))
                raise H.HCloudError("HCLOUD_EXIT", "denied", exit_code=1, stderr="denied")

            with self.assertRaises(H.HCloudError):
                S.create_from_plan(plan_file, h, True, False, None, 24, _auth_token(),
                                   runner_json=_fake_runner(_good_mapping()),
                                   runner=failing_runner)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:2], ["server", "create"])

    def test_receipt_path_validated_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, h = self._write_plan(tmp)
            blocker = Path(tmp) / "receipt.json"
            blocker.write_text("existing", encoding="utf-8")
            writes: list = []

            def runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                writes.append(argv)
                return "{}"

            with self.assertRaises(H.HCloudError) as ctx:
                S.create_from_plan(plan_file, h, True, False, str(blocker), 24,
                                   _auth_token(),
                                   runner_json=_fake_runner(_good_mapping()), runner=runner)
            self.assertEqual(ctx.exception.code, "RECEIPT_EXISTS")
            self.assertEqual(writes, [])

    def test_timeout_reports_uncertain_not_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, h = self._write_plan(tmp)

            def timeout_runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                raise H.HCloudError("TIMEOUT", "timed out after 30s: server.")

            # Readback itself fails -> uncertain_unknown (conservative, retained).
            with self.assertRaises(S.UncertainError) as ctx:
                S.create_from_plan(plan_file, h, True, False, None, 24, _auth_token(),
                                   runner_json=_fake_runner(_good_mapping()),
                                   runner=timeout_runner)
            self.assertEqual(ctx.exception.code, "UNCERTAIN_UNKNOWN")
            # Readback returns a different server -> uncertain_missing.
            mapping = _good_mapping()

            def mismatch_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                if argv[:2] == ["server", "describe"]:
                    return {"id": 5, "name": "other"}
                return _fake_runner(mapping)(argv, auth, timeout, hcloud_bin)

            with self.assertRaises(S.UncertainError) as ctx_mid:
                S.create_from_plan(plan_file, h, True, False, None, 24, _auth_token(),
                                   runner_json=mismatch_json, runner=timeout_runner)
            self.assertEqual(ctx_mid.exception.code, "UNCERTAIN_MISSING")
            # Present after timeout -> uncertain_exists (stateful: list empty
            # at preflight, describe finds the server after the write attempt).
            mapping2 = _good_mapping()

            def created_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                if argv[:2] == ["server", "describe"]:
                    return {"id": 99, "name": "web-1"}
                return _fake_runner(mapping2)(argv, auth, timeout, hcloud_bin)

            with self.assertRaises(S.UncertainError) as ctx2:
                S.create_from_plan(plan_file, h, True, False, None, 24, _auth_token(),
                                   runner_json=created_json, runner=timeout_runner)
            self.assertEqual(ctx2.exception.code, "UNCERTAIN_EXISTS")

    def test_failed_cli_with_existing_resource_is_uncertain(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, h = self._write_plan(tmp)
            mapping = _good_mapping()
            # Preflight sees free name, but readback finds it (created despite CLI error).
            state = {"describe_calls": 0}

            def runner_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                if argv[:2] == ["server", "describe"]:
                    state["describe_calls"] += 1
                    return {"name": "web-1", "id": 7}
                return _fake_runner(mapping)(argv, auth, timeout, hcloud_bin)

            def failing(argv, auth, timeout=None, hcloud_bin="hcloud"):
                raise H.HCloudError("HCLOUD_EXIT", "exit 1", exit_code=1)

            with self.assertRaises(S.UncertainError) as ctx:
                S.create_from_plan(plan_file, h, True, False, None, 24,
                                   _auth_token(), runner_json=runner_json, runner=failing)
            self.assertEqual(ctx.exception.code, "UNCERTAIN_EXISTS")

class LiveFixtureTest(unittest.TestCase):
    """Observed hcloud 1.61 shapes: name/id locations, duplicate images."""

    def test_old_cli_locations_name_id_pass_unknown_availability(self):
        payload = _payload()
        mapping = _good_mapping()
        mapping["types"] = [{"id": 22, "name": "cx22", "architecture": "x86",
                             "locations": [{"id": 1, "name": "fsn1", "deprecation": None},
                                           {"id": 2, "name": "nbg1", "deprecation": None}]}]
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertTrue(by_name["location_supported"]["ok"])
        self.assertTrue(by_name["location_available"]["ok"])
        self.assertIn("unknown", by_name["location_available"]["detail"].lower())
        self.assertNotIn("available=true", by_name["location_available"]["detail"])
        self.assertTrue(result["passed"], result)

    def test_image_duplicates_select_matching_arch(self):
        dupes = [{"id": 10, "name": "ubuntu-24.04", "architecture": "x86", "deprecation": None},
                 {"id": 11, "name": "ubuntu-24.04", "architecture": "arm", "deprecation": None}]
        # cax (arm) must not false-mismatch on first x86 record.
        arm_type = {"id": 31, "name": "cax11", "architecture": "arm",
                    "locations": [{"location": "fsn1", "available": True, "deprecation": None}]}
        mapping = _good_mapping()
        mapping["types"] = [arm_type]
        mapping["images"] = dupes
        payload = _payload(server_type="cax11")
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        self.assertTrue(result["passed"], result)
        # x86 still passes.
        mapping["types"] = [_type_ok()]
        payload2 = _payload()
        result2 = S.preflight(payload2, _auth_token(), runner_json=_fake_runner(mapping))
        self.assertTrue(result2["passed"], result2)

    def test_exact_image_id_can_fail_incompatible(self):
        dupes = [{"id": 10, "name": "ubuntu-24.04", "architecture": "x86", "deprecation": None},
                 {"id": 11, "name": "ubuntu-24.04", "architecture": "arm", "deprecation": None}]
        arm_type = {"id": 31, "name": "cax11", "architecture": "arm",
                    "locations": [{"location": "fsn1", "available": True, "deprecation": None}]}
        mapping = _good_mapping()
        mapping["types"] = [arm_type]
        mapping["images"] = dupes
        payload = _payload(server_type="cax11", image="10")
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertFalse(by_name["arch_compatible"]["ok"])
        self.assertFalse(result["passed"])

    def test_readback_direct_by_numeric_id_confirms_created(self):
        # P1: describe {id:123,name} by "123" must confirm, not uncertain.
        with tempfile.TemporaryDirectory() as tmp:
            obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
            plan_file = str(Path(tmp) / "plan.json")
            S.write_plan_file(obj, plan_file)
            mapping = _good_mapping()

            def runner_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                if argv[:2] == ["server", "describe"]:
                    return {"id": 123, "name": "web-1",
                            "server_type": {"name": "cx22"},
                            "location": {"name": "fsn1"},
                            "image": {"name": "ubuntu-24.04"}}
                return _fake_runner(mapping)(argv, auth, timeout, hcloud_bin)

            def runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                self.assertEqual(argv[:2], ["server", "create"])
                return json.dumps({"server": {"id": 123, "name": "web-1"}})

            receipt = S.create_from_plan(plan_file, obj["plan_hash"], True, False,
                                         None, 24, _auth_token(),
                                         runner_json=runner_json, runner=runner)
            self.assertEqual(receipt["status"], "created")

    def test_readback_id_mismatch_is_uncertain(self):
        with tempfile.TemporaryDirectory() as tmp:
            obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
            plan_file = str(Path(tmp) / "plan.json")
            S.write_plan_file(obj, plan_file)
            mapping = _good_mapping()

            def runner_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
                if argv[:2] == ["server", "describe"]:
                    return {"id": 999, "name": "web-1"}
                return _fake_runner(mapping)(argv, auth, timeout, hcloud_bin)

            def runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                return json.dumps({"server": {"id": 123, "name": "web-1"}})

            with self.assertRaises(S.UncertainError) as ctx:
                S.create_from_plan(plan_file, obj["plan_hash"], True, False,
                                   None, 24, _auth_token(),
                                   runner_json=runner_json, runner=runner)
            self.assertEqual(ctx.exception.code, "UNCERTAIN_UNKNOWN")


class ReceiptRedactionTest(unittest.TestCase):
    def test_receipt_redacted_and_digests_printable(self):
        with tempfile.TemporaryDirectory() as tmp:
            ud = Path(tmp) / "ud.txt"
            ud.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04",
                                ["key-a"], user_data_path=str(ud))
            plan_file = str(Path(tmp) / "plan.json")
            S.write_plan_file(obj, plan_file)
            receipt_file = str(Path(tmp) / "receipt.json")
            with patch.dict(os.environ, {"HCLOUD_TOKEN": "sekrit-xyz"}, clear=False):
                receipt = S.create_from_plan(plan_file, obj["plan_hash"], True, True,
                                             receipt_file, 24, _auth_token(),
                                             runner_json=_fake_runner(_good_mapping()))
            body = Path(receipt_file).read_text(encoding="utf-8")
            self.assertNotIn("sekrit-xyz", body)
            self.assertNotIn("echo hi", body)
            self.assertEqual(receipt["plan_hash"], obj["plan_hash"])
            self.assertTrue(receipt["user_data_sha256"].startswith("sha256:"))
            self.assertIn(obj["plan_hash"], body)


class FreezeRegressionTest(unittest.TestCase):
    """Empty-hash bypass, naive time, non-finite age, incomplete provider data."""

    def _write(self, tmp, **over):
        obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
        if over:
            obj["plan"].update(over)
            obj["plan_hash"] = S.plan_hash_of(obj["plan"])
        plan_file = str(Path(tmp) / "plan.json")
        S.write_plan_file(obj, plan_file)
        return plan_file, obj

    def test_empty_and_none_hash_never_reach_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, obj = self._write(tmp)
            writes: list = []

            def runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                writes.append(argv)
                return "{}"

            for bad in ("", "   ", None, "not-a-hash", "sha256:xyz"):
                with self.subTest(bad=bad):
                    with self.assertRaises(S.PlanError) as ctx:
                        S.create_from_plan(plan_file, bad, True, False, None, 24,
                                           _auth_token(),
                                           runner_json=_fake_runner(_good_mapping()),
                                           runner=runner)
                    self.assertEqual(ctx.exception.code, "PLAN_HASH_MISMATCH")
            self.assertEqual(writes, [])
            # None stays legal for offline load (preflight path).
            payload, h = S.load_plan(plan_file, None, 24)
            self.assertEqual(h, obj["plan_hash"])

    def test_naive_created_at_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, obj = self._write(tmp)
            tampered = json.loads(Path(plan_file).read_text(encoding="utf-8"))
            tampered["plan"]["created_at"] = "2026-01-01T00:00:00"
            tampered["plan_hash"] = S.plan_hash_of(tampered["plan"])
            Path(plan_file).write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(S.PlanError) as ctx:
                S.load_plan(plan_file, tampered["plan_hash"], 24)
            self.assertEqual(ctx.exception.code, "PLAN_INVALID")

    def test_nonfinite_max_age_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, obj = self._write(tmp)
            for bad in (float("nan"), float("inf"), 0, -5, "soon"):
                with self.subTest(bad=bad):
                    with self.assertRaises(S.PlanError) as ctx:
                        S.load_plan(plan_file, obj["plan_hash"], bad)
                    self.assertEqual(ctx.exception.code, "PLAN_INVALID")

    def test_missing_locations_blocks(self):
        payload = _payload()
        mapping = _good_mapping()
        mapping["types"] = [{"id": 1, "name": "cx22", "architecture": "x86"}]
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        self.assertFalse(result["passed"])
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertFalse(by_name["location_supported"]["ok"])

    def test_missing_arch_blocks(self):
        payload = _payload()
        mapping = _good_mapping()
        mapping["types"] = [{"id": 1, "name": "cx22",
                             "locations": [{"location": "fsn1", "available": True,
                                            "deprecation": None}]}]
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertFalse(by_name["arch_compatible"]["ok"])
        self.assertFalse(result["passed"])

    def test_ssh_key_numeric_id_accepted(self):
        payload = _payload(ssh_keys=["4242"])
        mapping = _good_mapping()
        mapping["keys"] = [{"id": 4242, "name": "laptop"}]
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertTrue(by_name["ssh_keys_exist"]["ok"], result)

    def test_location_numeric_id_accepted(self):
        payload = _payload(location="1")
        mapping = _good_mapping()
        mapping["locations"] = [{"id": 1, "name": "fsn1"}]
        mapping["types"] = [{"id": 22, "name": "cx22", "architecture": "x86",
                             "locations": [{"id": 1, "name": "fsn1", "deprecation": None}]}]
        result = S.preflight(payload, _auth_token(), runner_json=_fake_runner(mapping))
        by_name = {c["check"]: c for c in result["checks"]}
        self.assertTrue(by_name["location_exists"]["ok"], result)
        self.assertTrue(by_name["location_supported"]["ok"], result)

    def test_malformed_probe_shape_rejected(self):
        payload = _payload()

        def bad_json(argv, auth, timeout=None, hcloud_bin="hcloud"):
            if argv[:2] == ["server", "list"]:
                return {"unexpected": "dict"}
            return _fake_runner(_good_mapping())(argv, auth, timeout, hcloud_bin)

        with self.assertRaises(H.HCloudError) as ctx:
            S.preflight(payload, _auth_token(), runner_json=bad_json)
        self.assertEqual(ctx.exception.code, "HCLOUD_BAD_JSON")

    def test_leading_dash_identifiers_rejected_and_describe_has_double_dash(self):
        for bad_kwargs in (
            {"server_type": "-o"},
            {"location": "--help"},
            {"image": "-v"},
            {"ssh_keys": ["-bad-key"]},
            {"labels": ["-bad=val"]},
            {"labels": ["key=-bad"]},
            {"planned_context": "-bad-ctx"},
        ):
            kwargs = {
                "name": "web-1",
                "server_type": "cx22",
                "location": "fsn1",
                "image": "ubuntu-24.04",
                "ssh_keys": ["key-a"],
            }
            kwargs.update(bad_kwargs)
            with self.assertRaises(S.PlanError) as ctx:
                S.create_plan(**kwargs)
            self.assertEqual(ctx.exception.code, "PLAN_INVALID")

        seen_argv: list[list[str]] = []

        def spy_runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
            seen_argv.append(list(argv))
            return {"id": 42, "name": "web-1"}

        rb = S._readback("42", _auth_token(), "hcloud", 10, spy_runner, expected_id=42, expected_name="web-1")
        self.assertTrue(rb["found"])
        self.assertEqual(seen_argv[0], ["server", "describe", "-o", "json", "--", "42"])

        bad_rb = S._readback("-malicious-flag", _auth_token(), "hcloud", 10, spy_runner)
        self.assertFalse(bad_rb["ok"])
        self.assertIsNone(bad_rb["found"])

    def test_darwin_tmp_exemption_and_cfa_refusal(self):
        def fake_is_symlink(self_path: Path) -> bool:
            return self_path in (Path("/var"), Path("/tmp"), Path("/etc"))

        with patch.object(S.sys, "platform", "darwin"), patch.object(Path, "is_symlink", fake_is_symlink):
            S.check_no_symlink_chain(Path("/tmp/test-plan.json"), S.PlanError, "PLAN_INVALID", "symlink")

        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp) / "Documents"
            docs_dir.mkdir()
            target = docs_dir / "plan.json"
            with patch.object(S.sys, "platform", "win32"), patch.dict(S.os.environ, {"USERPROFILE": tmp}, clear=False):
                with self.assertRaises(S.PlanError) as ctx:
                    S.check_not_cfa_protected(target, S.PlanError, "PLAN_INVALID")
                self.assertEqual(ctx.exception.code, "PLAN_INVALID")

    def test_load_plan_rejects_oversized_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            dup_path = Path(tmp) / "dup.json"
            dup_path.write_text('{"plan": {}, "plan": {}, "plan_hash": "sha256:' + "0" * 64 + '"}', encoding="utf-8")
            with self.assertRaises(S.PlanError) as ctx:
                S.load_plan(str(dup_path))
            self.assertEqual(ctx.exception.code, "PLAN_INVALID")

            big_path = Path(tmp) / "big.json"
            big_path.write_bytes(b"{" + b" " * (S.MAX_PLAN_BYTES + 10) + b"}")
            with self.assertRaises(S.PlanError) as ctx2:
                S.load_plan(str(big_path))
            self.assertEqual(ctx2.exception.code, "PLAN_INVALID")


class CarbonPass1HardeningTest(unittest.TestCase):
    """Regression tests for F-01, F-04 (servers.py), and F-07."""

    def test_symlink_chain_top_down_reparse_tags_and_fail_closed_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            target = sub / "plan.json"

            # 1. Verify top-down inspection order (ancestors before leaf)
            visited: list[Path] = []
            real_lstat = os.lstat

            def spy_lstat(p):
                visited.append(Path(p))
                return real_lstat(p)

            with patch.object(S.os, "lstat", side_effect=spy_lstat):
                S.check_no_symlink_chain(target, S.PlanError, "PLAN_INVALID", "symlink")
            self.assertGreaterEqual(visited.index(target), visited.index(sub))
            self.assertGreaterEqual(visited.index(sub), visited.index(root))

            # 2. Reparse tag 0xA0000003 (junction) and 0xA000000C (symlink) rejected;
            #    OneDrive cloud tag 0x9000001A allowed.
            def fake_stat_with_tag(tag: int):
                def _lstat(p):
                    if Path(p) == sub:
                        return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=tag)
                    return real_lstat(p)
                return _lstat

            for bad_tag in (0xA0000003, 0xA000000C):
                with self.subTest(tag=hex(bad_tag)):
                    with patch.object(S.os, "lstat", side_effect=fake_stat_with_tag(bad_tag)):
                        with self.assertRaises(S.PlanError) as ctx:
                            S.check_no_symlink_chain(target, S.PlanError, "PLAN_INVALID", "reparse")
                    self.assertEqual(ctx.exception.code, "PLAN_INVALID")

            # OneDrive cloud placeholder tag (non-name-surrogate) must be allowed
            with patch.object(S.os, "lstat", side_effect=fake_stat_with_tag(0x9000001A)), \
                    patch.object(Path, "is_symlink", return_value=False):
                S.check_no_symlink_chain(target, S.PlanError, "PLAN_INVALID", "reparse")

            # 3. ELOOP and PermissionError must fail closed
            for err_exc in (
                OSError(errno.ELOOP, "Too many symbolic links"),
                PermissionError(errno.EACCES, "Permission denied"),
            ):
                with self.subTest(exc=type(err_exc).__name__):
                    def fail_lstat(p, exc=err_exc):
                        if Path(p) == sub:
                            raise exc
                        return real_lstat(p)

                    with patch.object(S.os, "lstat", side_effect=fail_lstat):
                        with self.assertRaises(S.PlanError) as ctx:
                            S.check_no_symlink_chain(target, S.PlanError, "PLAN_INVALID", "blocked")
                    self.assertEqual(ctx.exception.code, "PLAN_INVALID")

    @unittest.skipUnless(sys.platform == "win32", "Windows NTFS junction regression test")
    def test_windows_ntfs_junction_refused_across_all_paths(self):
        import _winapi

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_dir = root / "real_target"
            real_dir.mkdir()
            safe_dir = root / "safe_dir"
            safe_dir.mkdir()
            junc_dir = root / "junction_dir"
            _winapi.CreateJunction(str(real_dir), str(junc_dir))
            try:
                # Prepare real plan & user-data inside real_dir
                real_ud = real_dir / "ud.yaml"
                real_ud.write_text("#cloud-config\npackages: []\n", encoding="utf-8")
                plan = S.create_plan("web-1", "cx23", "fsn1", "ubuntu-24.04", ["key-a"])
                real_plan = real_dir / "existing.json"
                S.write_plan_file(plan, str(real_plan))

                # --out via junction refused
                with self.assertRaises(S.PlanError) as ctx:
                    S.write_plan_file(plan, str(junc_dir / "plan.json"))
                self.assertEqual(ctx.exception.code, "PLAN_INVALID")
                self.assertFalse((real_dir / "plan.json").exists())

                # --plan via junction refused
                with self.assertRaises(S.PlanError) as ctx:
                    S.load_plan(str(junc_dir / "existing.json"))
                self.assertEqual(ctx.exception.code, "PLAN_INVALID")

                # --user-data via junction refused
                with self.assertRaises(S.PlanError) as ctx:
                    S.create_plan(
                        "web-1", "cx23", "fsn1", "ubuntu-24.04", ["key-a"],
                        user_data_path=str(junc_dir / "ud.yaml"),
                    )
                self.assertEqual(ctx.exception.code, "USERDATA_INVALID")

                # --receipt via junction refused (validate + write)
                with self.assertRaises(S.CreateError) as ctx:
                    S.validate_receipt_path(str(junc_dir / "receipt.json"))
                self.assertEqual(ctx.exception.code, "RECEIPT_PATH_INVALID")
                with self.assertRaises(S.CreateError) as ctx:
                    S._write_receipt_file({"ok": True}, str(junc_dir / "receipt.json"))
                self.assertEqual(ctx.exception.code, "RECEIPT_PATH_INVALID")

                # Unnormalized '..' traversing through a junction before collapse refused
                dotdot_through_junc = junc_dir / ".." / "safe_dir" / "plan.json"
                with self.assertRaises(S.PlanError) as ctx:
                    S.write_plan_file(plan, str(dotdot_through_junc))
                self.assertEqual(ctx.exception.code, "PLAN_INVALID")

                # Unnormalized '..' collapsing into a junction refused
                dotdot_into_junc = safe_dir / ".." / "junction_dir" / "plan.json"
                with self.assertRaises(S.PlanError) as ctx:
                    S.write_plan_file(plan, str(dotdot_into_junc))
                self.assertEqual(ctx.exception.code, "PLAN_INVALID")
            finally:
                try:
                    os.rmdir(str(junc_dir))
                except OSError:
                    pass

    def test_validate_receipt_path_random_o_excl_probe_and_no_unowned_unlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Pre-plant old predictable filename: must remain untouched
            predictable = root / f".lh-receipt-probe-{os.getpid()}"
            predictable.write_text("keep-me", encoding="utf-8")

            seen_calls: list[tuple[str, int]] = []
            real_open = os.open

            def spy_open(path_str, flags, mode=0o777):
                seen_calls.append((path_str, flags))
                return real_open(path_str, flags, mode)

            with patch.object(S.os, "open", side_effect=spy_open):
                S.validate_receipt_path(str(root / "receipt.json"))
            self.assertEqual(predictable.read_text(encoding="utf-8"), "keep-me")
            self.assertEqual(len(seen_calls), 1)
            probe_name = Path(seen_calls[0][0]).name
            probe_flags = seen_calls[0][1]
            self.assertTrue(probe_name.startswith(f".lh-receipt-probe-{os.getpid()}-"))
            self.assertEqual(len(probe_name.rsplit("-", 1)[1]), 16)
            self.assertTrue(probe_flags & os.O_EXCL)
            self.assertTrue(probe_flags & os.O_CREAT)
            if hasattr(os, "O_NOFOLLOW"):
                self.assertTrue(probe_flags & os.O_NOFOLLOW)

            # If os.open fails with FileExistsError (collision), pre-existing file must NOT be unlinked
            fixed_hex = b"\xab" * 8
            existing_probe = root / f".lh-receipt-probe-{os.getpid()}-{fixed_hex.hex()}"
            existing_probe.write_text("do-not-delete", encoding="utf-8")
            with patch.object(S.os, "urandom", return_value=fixed_hex):
                with self.assertRaises(S.CreateError) as ctx:
                    S.validate_receipt_path(str(root / "receipt2.json"))
            self.assertEqual(ctx.exception.code, "RECEIPT_PATH_INVALID")
            self.assertTrue(existing_probe.exists())
            self.assertEqual(existing_probe.read_text(encoding="utf-8"), "do-not-delete")

    def test_load_plan_and_post_create_handle_deep_recursion_json(self):
        # Deterministic across Python 3.11-3.14+ via loads_json_bounded(max_depth=64).
        deep_json = ("[" * 2000) + ("]" * 2000)
        with tempfile.TemporaryDirectory() as tmp:
            bad_plan = Path(tmp) / "deep.json"
            bad_plan.write_text(deep_json, encoding="utf-8")
            with self.assertRaises(S.PlanError) as ctx:
                S.load_plan(str(bad_plan))
            self.assertEqual(ctx.exception.code, "PLAN_INVALID")

            # Post-create deeply nested stdout (600, 1200, 2000) must still run readback & write receipt
            for idx, depth in enumerate((600, 1200, 2000)):
                nested = ("[" * depth) + ("]" * depth)
                obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
                plan_file = str(Path(tmp) / f"plan-{idx}.json")
                S.write_plan_file(obj, plan_file)
                receipt_file = str(Path(tmp) / f"receipt-{idx}.json")
                mapping = _good_mapping()

                def describe_exists(argv, auth, timeout=None, hcloud_bin="hcloud"):
                    if argv[:2] == ["server", "describe"]:
                        return {"id": 55, "name": "web-1"}
                    return _fake_runner(mapping)(argv, auth, timeout, hcloud_bin)

                with self.assertRaises(S.UncertainError) as ctx2:
                    S.create_from_plan(
                        plan_file, obj["plan_hash"], True, False, receipt_file, 24,
                        _auth_token(), runner_json=describe_exists,
                        runner=lambda argv, auth, timeout=None, hcloud_bin="hcloud", out=nested: out,
                    )
                self.assertEqual(ctx2.exception.code, "UNCERTAIN_EXISTS")
                saved = json.loads(Path(receipt_file).read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "uncertain_exists")
                self.assertIn("invalid JSON", saved["error"])
                self.assertTrue(saved["readback"]["found"])

    def test_load_plan_validates_user_data_and_onedrive_commercial_cfa(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Invalid header in plan user_data (even with valid digest + plan_hash)
            obj = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
            bad_ud = "plain text without cloud-config or shebang\n"
            obj["plan"]["user_data"] = bad_ud
            obj["plan"]["user_data_sha256"] = S.PLAN_HASH_PREFIX + S._sha_hex(bad_ud.encode("utf-8"))
            obj["plan_hash"] = S.plan_hash_of(obj["plan"])
            p1 = Path(tmp) / "bad_ud.json"
            S.write_plan_file(obj, str(p1))
            with self.assertRaises(S.PlanError) as ctx1:
                S.load_plan(str(p1), obj["plan_hash"], 24)
            self.assertEqual(ctx1.exception.code, "USERDATA_INVALID")

            # 2. Oversized user_data in plan (> 32768 bytes)
            obj2 = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
            big_ud = "#cloud-config\n" + ("a" * S.MAX_USERDATA_BYTES)
            obj2["plan"]["user_data"] = big_ud
            obj2["plan"]["user_data_sha256"] = S.PLAN_HASH_PREFIX + S._sha_hex(big_ud.encode("utf-8"))
            obj2["plan_hash"] = S.plan_hash_of(obj2["plan"])
            p2 = Path(tmp) / "big_ud.json"
            S.write_plan_file(obj2, str(p2))
            with self.assertRaises(S.PlanError) as ctx2:
                S.load_plan(str(p2), obj2["plan_hash"], 24)
            self.assertEqual(ctx2.exception.code, "USERDATA_INVALID")

            # 3. Non-null digest when user_data is None
            obj3 = S.create_plan("web-1", "cx22", "fsn1", "ubuntu-24.04", ["key-a"])
            obj3["plan"]["user_data"] = None
            obj3["plan"]["user_data_sha256"] = "sha256:" + ("0" * 64)
            obj3["plan_hash"] = S.plan_hash_of(obj3["plan"])
            p3 = Path(tmp) / "dangling_digest.json"
            S.write_plan_file(obj3, str(p3))
            with self.assertRaises(S.PlanError) as ctx3:
                S.load_plan(str(p3), obj3["plan_hash"], 24)
            self.assertEqual(ctx3.exception.code, "PLAN_TAMPERED")

            # 4. OneDriveCommercial ("OneDrive - Contoso Corp") blocked outside Documents/Desktop
            od_org = Path(tmp) / "OneDrive - Contoso Corp"
            od_sub = od_org / "Ops" / "Plans"
            od_sub.mkdir(parents=True)
            target = od_sub / "plan.json"
            with patch.object(S.sys, "platform", "win32"), \
                    patch.dict(S.os.environ, {"OneDriveCommercial": str(od_org)}, clear=False):
                with self.assertRaises(S.PlanError) as ctx4:
                    S.check_not_cfa_protected(target, S.PlanError, "PLAN_INVALID")
                self.assertEqual(ctx4.exception.code, "PLAN_INVALID")

    def test_create_from_plan_normalizes_argv_selectors_and_preserves_case(self):
        # P2-04: uppercase slugs and leading-zero IDs normalized in create argv;
        # exact case preserved for --name, non-numeric --ssh-key, and --label.
        with tempfile.TemporaryDirectory() as tmp:
            def catalog_runner(argv, auth, timeout=None, hcloud_bin="hcloud"):
                key = " ".join(argv[:2])
                if key == "server list":
                    return []
                if key == "server-type list":
                    return [{
                        "id": 101,
                        "name": "cx23",
                        "architecture": "x86",
                        "locations": [{"id": 1, "name": "fsn1", "available": True, "deprecation": None}],
                    }]
                if key == "location list":
                    return [{"id": 1, "name": "fsn1"}]
                if key == "image list":
                    return [{"id": 10, "name": "ubuntu-24.04", "architecture": "x86", "deprecation": None}]
                if key == "ssh-key list":
                    return [
                        {"id": 4242, "name": "num-key"},
                        {"id": 99, "name": "My-Deploy-Key"},
                    ]
                if key == "server describe":
                    return {
                        "id": 77,
                        "name": "Web-Prod-01",
                        "server_type": {"id": 101, "name": "cx23"},
                        "location": {"id": 1, "name": "fsn1"},
                        "image": {"id": 10, "name": "ubuntu-24.04"},
                    }
                raise AssertionError(f"unexpected {argv}")

            # 1. Uppercase slugs + mixed-case name/ssh-key/label + leading-zero numeric key
            plan_upper = S.create_plan(
                "Web-Prod-01",
                "CX23",
                "FSN1",
                "UBUNTU-24.04",
                ["My-Deploy-Key", "04242"],
                labels=["Env=Prod"],
            )
            p1 = str(Path(tmp) / "upper.json")
            S.write_plan_file(plan_upper, p1)
            seen_argv: list[list[str]] = []

            def fake_create(argv, auth, timeout=None, hcloud_bin="hcloud"):
                seen_argv.append(list(argv))
                return json.dumps({"server": {"id": 77, "name": "Web-Prod-01"}})

            receipt = S.create_from_plan(
                p1, plan_upper["plan_hash"], True, False, None, 24,
                _auth_token(), runner_json=catalog_runner, runner=fake_create,
            )
            self.assertEqual(receipt["status"], "created")
            self.assertEqual(len(seen_argv), 1)
            cmd = seen_argv[0]
            self.assertEqual(cmd[cmd.index("--name") + 1], "Web-Prod-01")
            self.assertEqual(cmd[cmd.index("--type") + 1], "cx23")
            self.assertEqual(cmd[cmd.index("--location") + 1], "fsn1")
            self.assertEqual(cmd[cmd.index("--image") + 1], "ubuntu-24.04")
            ssh_vals = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--ssh-key"]
            self.assertEqual(ssh_vals, ["4242", "My-Deploy-Key"])
            self.assertEqual(cmd[cmd.index("--label") + 1], "Env=Prod")

            # 2. Leading-zero numeric IDs for type/location/image/ssh-key
            plan_num = S.create_plan(
                "Web-Prod-01",
                "0101",
                "01",
                "010",
                ["04242"],
            )
            p2 = str(Path(tmp) / "num.json")
            S.write_plan_file(plan_num, p2)
            seen_argv.clear()
            receipt2 = S.create_from_plan(
                p2, plan_num["plan_hash"], True, False, None, 24,
                _auth_token(), runner_json=catalog_runner, runner=fake_create,
            )
            self.assertEqual(receipt2["status"], "created")
            cmd2 = seen_argv[0]
            self.assertEqual(cmd2[cmd2.index("--type") + 1], "101")
            self.assertEqual(cmd2[cmd2.index("--location") + 1], "1")
            self.assertEqual(cmd2[cmd2.index("--image") + 1], "10")
            self.assertEqual(cmd2[cmd2.index("--ssh-key") + 1], "4242")

    def test_norm_numeric_handles_over_4300_digits(self):
        # P2-06: must not trip sys.get_int_max_str_digits ValueError.
        from legends_hetzner import inventory as inv

        huge = "9" * 4500
        self.assertEqual(S._norm_numeric(huge), huge)
        self.assertEqual(S._norm_numeric(("0" * 5000) + "42"), "42")
        self.assertEqual(S._norm_numeric("0" * 5000), "0")
        summary = inv._summarize_images([{"id": 1, "name": huge, "type": "snapshot"}])
        self.assertEqual(summary["by_type"], {"snapshot": 1})
        self.assertEqual(summary["deprecated_count"], 0)


if __name__ == "__main__":
    unittest.main()

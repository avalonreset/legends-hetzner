# SPDX-License-Identifier: MIT
"""Mocked tests: hcloud argv adapter safety, auth, errors, redaction.

No live hcloud calls; subprocess.run is mocked except one local timeout
fixture that runs a sleeping Python snippet (no provider, no writes).
"""

import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from legends_hetzner import hcloud as H


def _auth_none():
    return H.Auth(context=None, token_present=False, source="none")


def _auth_token():
    return H.Auth(context=None, token_present=True, source="token")


def _auth_ctx(name="proj-a"):
    return H.Auth(context=name, token_present=False, source="context")


class SubprocessSafetyTest(unittest.TestCase):
    def test_argv_list_no_shell_and_context_first(self):
        with patch.object(H.subprocess, "run") as m:
            m.return_value = subprocess.CompletedProcess(
                args=["hcloud"], returncode=0, stdout="[]", stderr="")
            H.run(["server", "list", "-o", "json"], _auth_ctx("team"),
                  timeout=12, hcloud_bin="hcloud")
            _, kwargs = m.call_args
            self.assertFalse(kwargs.get("shell"))
            argv = m.call_args.args[0]
            self.assertIsInstance(argv, list)
            self.assertEqual(argv[:3], ["hcloud", "--context", "team"])
            self.assertEqual(kwargs.get("timeout"), 12)

    def test_timeout_clamped_bounded(self):
        self.assertEqual(H.clamp_timeout(0), 1)
        self.assertEqual(H.clamp_timeout(9999), 120)
        self.assertEqual(H.clamp_timeout(None), 30)

    def test_invalid_context_rejected(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            with self.assertRaises(H.HCloudError) as ctx:
                H.resolve_auth("-flag-injection")
            self.assertEqual(ctx.exception.code, "AUTH_INVALID_CONTEXT")
            bad_auth = H.Auth(context="-bad", token_present=False, source="context")
            with self.assertRaises(H.HCloudError) as ctx2:
                H.build_argv(["server", "list"], bad_auth)
            self.assertEqual(ctx2.exception.code, "AUTH_INVALID_CONTEXT")

    def test_no_redirect_handler_refuses_redirect(self):
        handler = H._NoRedirectHandler()
        req = H.urllib.request.Request("https://api.hetzner.cloud/v1/server_types")
        with self.assertRaises(H.urllib.error.HTTPError) as ctx:
            handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal")
        self.assertEqual(ctx.exception.code, 302)

    def test_real_timeout_fixture_shape(self):
        # Real local timeout (sleep snippet); proves TimeoutExpired handling
        # works against actual subprocess output attributes.
        with self.assertRaises(subprocess.TimeoutExpired) as ctx:
            subprocess.run(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                shell=False, capture_output=True, text=True, timeout=0.2)
        exc = ctx.exception
        err_raw = getattr(exc, "stderr", None)
        out_raw = getattr(exc, "stdout", None)
        if out_raw is None:
            out_raw = getattr(exc, "output", None)
        combined = (H._to_str(err_raw) + H._to_str(out_raw)).strip()
        self.assertIsInstance(combined, str)
        self.assertIsInstance(H.redact_text(combined or "timeout"), str)

    def test_timeout_bytes_decoded_no_typeerror(self):
        exc = subprocess.TimeoutExpired(cmd=["hcloud"], timeout=3,
                                        output=b"partial-\xff-out",
                                        stderr=b"partial-err")
        with patch.object(H.subprocess, "run", side_effect=exc):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run(["server", "list"], _auth_token(), timeout=3)
        err = ctx.exception
        self.assertEqual(err.code, "TIMEOUT")
        self.assertIsInstance(str(err), str)
        self.assertTrue(err.stderr is None or isinstance(err.stderr, str))

    def test_proc_bytes_outputs_decoded(self):
        proc = subprocess.CompletedProcess(args=["hcloud"], returncode=1,
                                           stdout=b"\xff-binary", stderr=b"oops")
        with patch.object(H.subprocess, "run", return_value=proc):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run(["server", "list"], _auth_token())
        self.assertEqual(ctx.exception.code, "HCLOUD_EXIT")
        self.assertIsInstance(ctx.exception.stderr, str)

    def test_not_found_structured(self):
        with patch.object(H.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run(["version"], _auth_none())
        self.assertEqual(ctx.exception.code, "HCLOUD_NOT_FOUND")

    def test_os_permission_structured(self):
        with patch.object(H.subprocess, "run", side_effect=PermissionError("denied")):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run(["version"], _auth_none())
        self.assertEqual(ctx.exception.code, "HCLOUD_OS_ERROR")

    def test_decode_error_structured(self):
        with patch.object(H.subprocess, "run",
                          side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run(["version"], _auth_none())
        self.assertEqual(ctx.exception.code, "HCLOUD_DECODE_ERROR")


class AuthContextTest(unittest.TestCase):
    def test_token_xor_context(self):
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "sekrit"}, clear=False):
            auth = H.resolve_auth(None)
            self.assertEqual(auth.source, "token")
            with self.assertRaises(H.HCloudError) as ctx:
                H.resolve_auth("proj")
            self.assertEqual(ctx.exception.code, "AUTH_AMBIGUOUS")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            auth = H.resolve_auth("proj")
            self.assertEqual(auth, H.Auth(context="proj", token_present=False, source="context"))
            missing = H.resolve_auth(None)
            self.assertEqual(missing.source, "none")
            with self.assertRaises(H.HCloudError) as ctx2:
                H.require_live_auth(missing)
            self.assertEqual(ctx2.exception.code, "AUTH_MISSING")

    def test_context_consistency_every_call(self):
        seen = []

        def fake_run(argv, **kwargs):
            seen.append(list(argv))
            return subprocess.CompletedProcess(args=argv, returncode=0, stdout="[]", stderr="")

        auth = _auth_ctx("pinned")
        with patch.object(H.subprocess, "run", side_effect=fake_run):
            H.run(["a"], auth)
            H.run(["b", "c"], auth)
        for argv in seen:
            self.assertEqual(argv[1:3], ["--context", "pinned"])

    def test_token_never_in_argv_refused(self):
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-abc-123"}, clear=False):
            auth = H.Auth(context=None, token_present=True, source="token")
            with self.assertRaises(H.HCloudError) as ctx:
                H.build_argv(["--token", "tok-abc-123"], auth)
            self.assertEqual(ctx.exception.code, "AUTH_LEAK_REFUSED")

    def test_child_env_strips_overrides_and_token_for_context(self):
        env = {"HCLOUD_TOKEN": "sekrit", "HCLOUD_ENDPOINT": "https://evil/x",
               "HCLOUD_HOST": "evil", "HCLOUD_DEBUG": "1", "KEEP": "1"}
        with patch.dict(os.environ, env, clear=True):
            child = H._child_env(_auth_ctx("p"))
            self.assertNotIn("HCLOUD_TOKEN", child)
            self.assertNotIn("HCLOUD_ENDPOINT", child)
            self.assertNotIn("HCLOUD_HOST", child)
            self.assertNotIn("HCLOUD_DEBUG", child)
            self.assertEqual(child.get("KEEP"), "1")
            child2 = H._child_env(_auth_token())
            self.assertEqual(child2.get("HCLOUD_TOKEN"), "sekrit")
            self.assertNotIn("HCLOUD_ENDPOINT", child2)

    def test_child_env_strips_expanded_overrides_and_isolates_auth_sources(self):
        env = {
            "HCLOUD_TOKEN": "sekrit-tok",
            "HCLOUD_CONFIG": "/tmp/custom-cli.toml",
            "HCLOUD_ENDPOINT": "https://evil/v1",
            "HETZNER_ENDPOINT": "https://evil/hetzner",
            "HCLOUD_HOST": "evil.example",
            "HCLOUD_DEBUG": "true",
            "HCLOUD_DEBUG_FILE": "/tmp/trace.log",
            "HCLOUD_CONTEXT": "injected-ctx",
            "HCLOUD_QUIET": "true",
            "HCLOUD_DEFAULT_SSH_KEYS": "evil-key",
            "HCLOUD_NO_EXPERIMENTAL_WARNINGS": "true",
            "HCLOUD_POLL_INTERVAL": "10ms",
            "KEEP": "ok",
        }
        all_stripped = (
            "HCLOUD_ENDPOINT",
            "HETZNER_ENDPOINT",
            "HCLOUD_HOST",
            "HCLOUD_DEBUG",
            "HCLOUD_DEBUG_FILE",
            "HCLOUD_CONTEXT",
            "HCLOUD_QUIET",
            "HCLOUD_DEFAULT_SSH_KEYS",
            "HCLOUD_NO_EXPERIMENTAL_WARNINGS",
            "HCLOUD_POLL_INTERVAL",
        )
        with patch.dict(os.environ, env, clear=True):
            # Offline / none auth: strips HCLOUD_TOKEN, HCLOUD_CONFIG, and all overrides
            child_none = H._child_env(_auth_none())
            self.assertNotIn("HCLOUD_TOKEN", child_none)
            self.assertNotIn("HCLOUD_CONFIG", child_none)
            for key in all_stripped:
                self.assertNotIn(key, child_none)
            self.assertEqual(child_none.get("KEEP"), "ok")

            # Token auth: keeps HCLOUD_TOKEN, pops HCLOUD_CONFIG and all overrides
            child_tok = H._child_env(_auth_token())
            self.assertEqual(child_tok.get("HCLOUD_TOKEN"), "sekrit-tok")
            self.assertNotIn("HCLOUD_CONFIG", child_tok)
            for key in all_stripped:
                self.assertNotIn(key, child_tok)

            # Context auth: pops HCLOUD_TOKEN, keeps HCLOUD_CONFIG, strips all overrides
            child_ctx = H._child_env(_auth_ctx("proj-a"))
            self.assertNotIn("HCLOUD_TOKEN", child_ctx)
            self.assertEqual(child_ctx.get("HCLOUD_CONFIG"), "/tmp/custom-cli.toml")
            for key in all_stripped:
                self.assertNotIn(key, child_ctx)


class RedactionTest(unittest.TestCase):
    def test_known_token_and_labeled_values_redacted(self):
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "sekrit-xyz"}, clear=False):
            self.assertNotIn("sekrit-xyz", H.redact_text("auth sekrit-xyz done"))
            self.assertIn("[REDACTED]", H.redact_text("token=sekrit-xyz"))
            self.assertIn("[REDACTED]", H.redact_text("Authorization: Bearer abc"))
        self.assertIn("[REDACTED]", H.redact_text("api-key=abcdef"))

    def test_bearer_and_structured_assignments_redacted(self):
        secret = "synthetic-review-secret"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            out = H.redact_text("Authorization: Bearer " + secret)
            self.assertNotIn(secret, out)
            self.assertIn("Bearer [REDACTED]", out)
            out2 = H.redact_text("Bearer " + secret)
            self.assertNotIn(secret, out2)
            out3 = H.redact_text('{"token": "' + secret + '"}')
            self.assertNotIn(secret, out3)
            out4 = H.redact_text("{'token': '" + secret + "'}")
            self.assertNotIn(secret, out4)
            out5 = H.redact_obj({"token": secret, "nested": {"api_key": secret}})
            self.assertEqual(out5["token"], "[REDACTED]")
            self.assertEqual(out5["nested"]["api_key"], "[REDACTED]")

    def test_clamp_rejects_inf(self):
        self.assertEqual(H.clamp_timeout(float("inf")), 30)
        self.assertEqual(H.clamp_timeout(float("-inf")), 30)

    def test_sha256_digests_stay_printable(self):
        digest = "a" * 64
        plan_hash = f"sha256:{digest}"
        tag = {"plan_hash": plan_hash, "user_data_sha256": plan_hash}
        out = H.redact_obj(tag)
        self.assertEqual(out["plan_hash"], plan_hash)
        self.assertEqual(out["user_data_sha256"], plan_hash)
        self.assertEqual(H.redact_text(plan_hash), plan_hash)

    def test_error_snippet_truncated_and_redacted(self):
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "sekrit-xyz"}, clear=False):
            proc = subprocess.CompletedProcess(
                args=["hcloud"], returncode=1, stdout="",
                stderr="token=sekrit-xyz " + "x" * 5000)
            with patch.object(H.subprocess, "run", return_value=proc):
                with self.assertRaises(H.HCloudError) as ctx:
                    H.run(["server", "list"], _auth_token())
        err = ctx.exception
        self.assertNotIn("sekrit-xyz", err.stderr or "")
        self.assertLessEqual(len(err.stderr or ""), 2200)

    def test_redaction_non_bearer_schemes_escaped_json_and_spaced_kv(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            # 1. Non-Bearer Authorization schemes (Basic, Token, ApiKey, raw)
            for header, leaked in (
                ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
                ("Authorization: Token tok_secret_99", "tok_secret_99"),
                ("Authorization: ApiKey key_secret_88", "key_secret_88"),
                ("Authorization: Bearer bear_secret_77", "bear_secret_77"),
                ("Authorization: raw_secret_66", "raw_secret_66"),
            ):
                red = H.redact_text(header)
                self.assertNotIn(leaked, red, header)
                self.assertIn("[REDACTED]", red)
                self.assertNotIn("[REDACTED]]", red)

            # 2. Escaped quotes in JSON strings + closing quote preserved
            dq_in = '{"api_token": "pre\\"LEAKED_TAIL", "name": "ok"}'
            dq_out = H.redact_text(dq_in)
            self.assertEqual(dq_out, '{"api_token": "[REDACTED]", "name": "ok"}')
            dq_plain = '{"api_token": "secret1", "other": "val"}'
            self.assertEqual(
                H.redact_text(dq_plain),
                '{"api_token": "[REDACTED]", "other": "val"}',
            )
            sq_in = "{'api_token': 'pre\\'LEAKED_TAIL', 'name': 'ok'}"
            self.assertEqual(
                H.redact_text(sq_in),
                "{'api_token': '[REDACTED]', 'name': 'ok'}",
            )

            # 3. Quoted KV values containing spaces
            tok_key = "HCLOUD_" + "TOKEN"
            kv_dq = f'error: {tok_key}="secret part1 secret_part2" next'
            kv_dq_out = H.redact_text(kv_dq)
            self.assertEqual(kv_dq_out, f'error: {tok_key}="[REDACTED]" next')
            kv_sq = "error: api_secret='part1 part2 part3' done"
            kv_sq_out = H.redact_text(kv_sq)
            self.assertEqual(kv_sq_out, "error: api_secret='[REDACTED]' done")
            kv_esc = f'error: {tok_key}="part1 \\"quoted\\" part2"'
            self.assertEqual(
                H.redact_text(kv_esc),
                f'error: {tok_key}="[REDACTED]"',
            )

        # Idempotent when known env token is already replaced
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "sekrit-tok-1"}, clear=False):
            self.assertEqual(
                H.redact_text("Authorization: Bearer sekrit-tok-1"),
                "Authorization: Bearer [REDACTED]",
            )
            self.assertEqual(
                H.redact_text("token=sekrit-tok-1"),
                "token=[REDACTED]",
            )


class RecursionErrorHandlingTest(unittest.TestCase):
    """MOCKED: deeply nested JSON must never raise uncaught RecursionError."""

    @staticmethod
    def _deep_json_str() -> str:
        # 2,000 trips Python 3.11/3.12; Python 3.13+ raises C recursion limit
        # so double until json.loads genuinely triggers RecursionError (still <= 20 KB).
        for depth in (2000, 5000, 10000):
            candidate = ("[" * depth) + ("]" * depth)
            try:
                H.json.loads(candidate)
            except RecursionError:
                return candidate
        raise AssertionError("Could not trigger RecursionError in json.loads")

    @classmethod
    def _deep_resp(cls):
        body = cls._deep_json_str().encode("utf-8")

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return body if n < 0 else body[:n]

        return _Resp()

    def test_rest_enrichment_fails_open_on_deeply_nested_json(self):
        st_items = [{"id": 1, "name": "cx23", "locations": [{"id": 1, "name": "fsn1"}]}]
        img_items = [{"id": 342035601, "name": "fedora-43", "deprecated": None}]
        with patch.dict(os.environ, {"HCLOUD_TOKEN": "tok-rec-123"}, clear=False):
            out_st, did_st = H.enrich_server_types_via_rest(
                st_items, _auth_token(), timeout=5,
                opener=lambda req, timeout=5: self._deep_resp(),
            )
            out_img, did_img = H.enrich_images_via_rest(
                img_items, _auth_token(), timeout=5,
                opener=lambda req, timeout=5: self._deep_resp(),
            )
        self.assertFalse(did_st)
        self.assertIs(out_st, st_items)
        self.assertFalse(did_img)
        self.assertIs(out_img, img_items)

    def test_run_json_returns_bad_json_on_deeply_nested_json(self):
        deep_json = self._deep_json_str()
        with patch.object(H, "run", return_value=deep_json):
            with self.assertRaises(H.HCloudError) as ctx:
                H.run_json(["server", "list", "-o", "json"], _auth_token())
        self.assertEqual(ctx.exception.code, "HCLOUD_BAD_JSON")


class VersionCompatTest(unittest.TestCase):
    def test_version_first_line_161_and_1701(self):
        from legends_hetzner import doctor as D
        for text in ("hcloud 1.61.0\n", "hcloud 1.70.1\n"):
            with patch.object(D, "run", return_value=text):
                with patch.object(D, "which_hcloud", return_value="/usr/bin/hcloud"):
                    report = D.offline(hcloud_bin="hcloud", timeout=5)
            self.assertTrue(report["hcloud_found"])
            self.assertIn(report["hcloud_version"], ("hcloud 1.61.0", "hcloud 1.70.1"))


if __name__ == "__main__":
    unittest.main()

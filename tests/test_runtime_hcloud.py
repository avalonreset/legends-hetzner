# SPDX-License-Identifier: MIT
"""Mocked tests: hcloud argv adapter safety, auth, errors, redaction.

No live hcloud calls; subprocess.run is mocked except one local timeout
fixture that runs a sleeping Python snippet (no provider, no writes).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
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

    def test_redact_text_linear_time_no_redos(self):
        # P2-02: adversarial backtracking inputs must run in strict O(N) linear time.
        tok_key = "HCLOUD_" + "TOKEN"
        cases = (
            "token_" * 2000,
            '"' + ("a" * 50_000),
            f'{tok_key}="' + ("a" * 50_000),
            '{"token": "' + ("a" * 50_000),
            "'" + ("a" * 50_000),
            "api_secret='" + ("a" * 50_000),
            '\\"' * 20_000,
            "\\'" * 20_000,
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HCLOUD_TOKEN", None)
            for payload in cases:
                start = time.perf_counter()
                result = H.redact_text(payload)
                elapsed = time.perf_counter() - start
                self.assertIsInstance(result, str)
                self.assertLess(
                    elapsed,
                    0.5,
                    f"redact_text took {elapsed:.3f}s on len={len(payload)}",
                )
            # Unterminated KV assignment still redacts its secret value
            unterm = H.redact_text(f'{tok_key}="leaked_secret_value')
            self.assertNotIn("leaked_secret_value", unterm)
            self.assertIn("[REDACTED]", unterm)
            # Non-sensitive JSON keys stay intact alongside sensitive keys
            mixed = '{"note": "token", "ok": "keep", "api_secret": "hide\\"me", "tail": "stay"}'
            self.assertEqual(
                H.redact_text(mixed),
                '{"note": "token", "ok": "keep", "api_secret": "[REDACTED]", "tail": "stay"}',
            )

    def test_whitespace_padded_and_blank_hcloud_token(self):
        # P2-05: padded tokens redact/refuse consistently; blank tokens never corrupt text.
        padded = "  my-super-secret-token-value \r\n"
        with patch.dict(os.environ, {"HCLOUD_TOKEN": padded}, clear=False):
            auth = H.resolve_auth(None)
            self.assertEqual(auth.source, "token")
            red = H.redact_text("Error authenticating with my-super-secret-token-value")
            self.assertNotIn("my-super-secret-token-value", red)
            self.assertIn("[REDACTED]", red)
            with self.assertRaises(H.HCloudError) as ctx:
                H.build_argv(["server", "list", "my-super-secret-token-value"], auth)
            self.assertEqual(ctx.exception.code, "AUTH_LEAK_REFUSED")
            child = H._child_env(auth)
            self.assertEqual(child.get("HCLOUD_TOKEN"), "my-super-secret-token-value")

        with patch.dict(os.environ, {"HCLOUD_TOKEN": "   "}, clear=False):
            auth_none = H.resolve_auth(None)
            self.assertEqual(auth_none.source, "none")
            self.assertEqual(H.redact_text("   indented line   "), "   indented line   ")
            argv = H.build_argv(["server", "list", "   "], auth_none)
            self.assertEqual(argv[-1], "   ")
            child_tok = H._child_env(_auth_token())
            self.assertNotIn("HCLOUD_TOKEN", child_tok)


class ExecutableResolutionTest(unittest.TestCase):
    """P2-01: CWD hijack, script-shim hijack, and legitimate PATH link tests."""

    @staticmethod
    def _make_exec(path: Path, *, copy_real_win_exe: bool = False) -> Path:
        if sys.platform == "win32" and copy_real_win_exe:
            src = Path(os.environ.get("SystemRoot", "")) / "System32" / "whoami.exe"
            if src.is_file():
                shutil.copyfile(src, path)
                return path
        path.write_bytes(b"#!/bin/sh\necho ok\n")
        path.chmod(0o755)
        return path

    def test_blocks_cwd_hijack_relative_path_shims_and_drive_relative(self):
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work_cwd = root / "untrusted_cwd"
            work_cwd.mkdir()
            safe_bin = root / "safe_bin"
            safe_bin.mkdir()
            shim_dir = root / "shim_bin"
            shim_dir.mkdir()

            bin_name = "hcloud.exe" if sys.platform == "win32" else "hcloud"
            cwd_bin = self._make_exec(work_cwd / bin_name, copy_real_win_exe=True)
            safe_exe = self._make_exec(safe_bin / bin_name, copy_real_win_exe=True)

            # Create Windows script shims in both CWD and a PATH directory
            shim_files: list[Path] = []
            for ext in (".bat", ".cmd", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".ps1"):
                p = shim_dir / f"hcloud{ext}"
                p.write_text("echo hijacked\n", encoding="utf-8")
                p.chmod(0o755)
                shim_files.append(p)
                (work_cwd / f"hcloud{ext}").write_text("echo cwd\n", encoding="utf-8")

            try:
                os.chdir(work_cwd)

                # Empty PATH must never pick up CWD binary; real run() raises HCLOUD_NOT_FOUND
                with patch.dict(os.environ, {"PATH": ""}, clear=False):
                    self.assertIsNone(H.resolve_hcloud_executable("hcloud"))
                    self.assertIsNone(H.which_hcloud("hcloud"))
                    with self.assertRaises(H.HCloudError) as ctx:
                        H.run(["version"], _auth_none())
                    self.assertEqual(ctx.exception.code, "HCLOUD_NOT_FOUND")

                # Leading empty segment, '.', '..', and relative segments never pick CWD
                for bad_path in (
                    os.pathsep + str(safe_bin),
                    "." + os.pathsep + str(safe_bin),
                    ".." + os.pathsep + str(safe_bin),
                    f".{os.sep}" + os.pathsep + str(safe_bin),
                ):
                    with patch.dict(os.environ, {"PATH": bad_path}, clear=False):
                        resolved = H.resolve_hcloud_executable("hcloud")
                        self.assertEqual(resolved, os.path.abspath(str(safe_exe)), bad_path)

                # Script shims on PATH or via explicit path are always refused
                with patch.dict(os.environ, {"PATH": str(shim_dir)}, clear=False):
                    self.assertIsNone(H.resolve_hcloud_executable("hcloud"))
                for shim_path in shim_files:
                    self.assertIsNone(H.resolve_hcloud_executable(str(shim_path)), str(shim_path))

                # NUL bytes are always refused
                self.assertIsNone(H.resolve_hcloud_executable("hcloud\x00"))
                self.assertIsNone(H.resolve_hcloud_executable(str(safe_exe) + "\x00"))

                if sys.platform == "win32":
                    # Explicit CWD on PATH is skipped on Windows
                    with patch.dict(
                        os.environ,
                        {"PATH": str(work_cwd) + os.pathsep + str(safe_bin)},
                        clear=False,
                    ):
                        self.assertEqual(
                            H.resolve_hcloud_executable("hcloud"),
                            os.path.abspath(str(safe_exe)),
                        )
                    # Quoted Windows PATH entry works
                    with patch.dict(os.environ, {"PATH": f'"{safe_bin}"'}, clear=False):
                        self.assertEqual(
                            H.resolve_hcloud_executable("hcloud"),
                            os.path.abspath(str(safe_exe)),
                        )
                    # Drive-relative path (e.g. C:hcloud.exe) is rejected even though CWD has it
                    drive_rel = f"{cwd_bin.drive}hcloud.exe"
                    self.assertIsNone(H.resolve_hcloud_executable(drive_rel))
                    with self.assertRaises(H.HCloudError) as ctx_dr:
                        H.run(["version"], _auth_none(), hcloud_bin=drive_rel)
                    self.assertEqual(ctx_dr.exception.code, "HCLOUD_NOT_FOUND")
                    # Real subprocess execution uses safe_bin, never broken CWD hcloud.exe
                    cwd_bin.write_bytes(b"NOT-A-VALID-PE")
                    with patch.dict(
                        os.environ,
                        {"PATH": os.pathsep + str(safe_bin)},
                        clear=False,
                    ):
                        out = H.run([], _auth_none())
                    self.assertTrue(out.strip())
            finally:
                os.chdir(old_cwd)

    def test_preserves_legitimate_path_links_and_blocks_cwd_redirects(self):
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work_cwd = root / "work_cwd"
            work_cwd.mkdir()
            work_sub = work_cwd / "sub"
            work_sub.mkdir()
            cellar = root / "cellar" / "hcloud" / "1.72.1" / "bin"
            cellar.mkdir(parents=True)

            bin_name = "hcloud.exe" if sys.platform == "win32" else "hcloud"
            real_target = self._make_exec(cellar / bin_name)
            self._make_exec(work_cwd / bin_name)
            self._make_exec(work_sub / bin_name)

            created_junctions: list[Path] = []
            try:
                os.chdir(work_cwd)
                if sys.platform == "win32":
                    import _winapi

                    # Scoop/WinGet-style junction to legitimate package dir resolves cleanly
                    pkg_junc = root / "current"
                    _winapi.CreateJunction(str(cellar), str(pkg_junc))
                    created_junctions.append(pkg_junc)

                    # Evil junctions redirecting into CWD and CWD/sub must be skipped
                    junc_cwd = root / "junc_cwd"
                    _winapi.CreateJunction(str(work_cwd), str(junc_cwd))
                    created_junctions.append(junc_cwd)
                    junc_sub = root / "junc_sub"
                    _winapi.CreateJunction(str(work_sub), str(junc_sub))
                    created_junctions.append(junc_sub)

                    path_val = os.pathsep.join([str(junc_cwd), str(junc_sub), str(junc_cwd / "sub"), str(pkg_junc)])
                    with patch.dict(os.environ, {"PATH": path_val}, clear=False):
                        resolved = H.resolve_hcloud_executable("hcloud")
                    self.assertEqual(resolved, os.path.abspath(str(pkg_junc / bin_name)))

                    # Running from a parent directory (such as user profile, even with
                    # Windows 8.3 short-path aliases like RUNNER~1 vs runneradmin) still
                    # finds legitimate WinGet/Scoop binaries under a nested subdirectory.
                    os.chdir(root)
                    self._make_exec(root / bin_name)
                    with patch.dict(
                        os.environ,
                        {"PATH": str(root) + os.pathsep + str(pkg_junc)},
                        clear=False,
                    ):
                        resolved_from_parent = H.resolve_hcloud_executable("hcloud")
                    self.assertEqual(
                        resolved_from_parent,
                        os.path.abspath(str(pkg_junc / bin_name)),
                    )
                    os.chdir(work_cwd)

                    # File symlink (WinGet Links style) if OS grants symlink privilege
                    links_dir = root / "winget_links"
                    links_dir.mkdir()
                    link_exe = links_dir / bin_name
                    try:
                        os.symlink(str(real_target), str(link_exe))
                    except OSError:
                        pass
                    else:
                        with patch.dict(os.environ, {"PATH": str(links_dir)}, clear=False):
                            self.assertEqual(
                                H.resolve_hcloud_executable("hcloud"),
                                os.path.abspath(str(link_exe)),
                            )
                        # Symlink redirecting into CWD must be rejected
                        evil_links = root / "evil_links"
                        evil_links.mkdir()
                        os.symlink(str(work_cwd / bin_name), str(evil_links / bin_name))
                        with patch.dict(
                            os.environ,
                            {"PATH": str(evil_links) + os.pathsep + str(links_dir)},
                            clear=False,
                        ):
                            self.assertEqual(
                                H.resolve_hcloud_executable("hcloud"),
                                os.path.abspath(str(link_exe)),
                            )
                else:
                    # POSIX Homebrew/Nix-style symlink on PATH resolves cleanly
                    brew_bin = root / "homebrew_bin"
                    brew_bin.mkdir()
                    link_bin = brew_bin / bin_name
                    os.symlink(str(real_target), str(link_bin))
                    with patch.dict(os.environ, {"PATH": str(brew_bin)}, clear=False):
                        self.assertEqual(
                            H.resolve_hcloud_executable("hcloud"),
                            os.path.abspath(str(link_bin)),
                        )
            finally:
                os.chdir(old_cwd)
                for junc in created_junctions:
                    try:
                        os.rmdir(str(junc))
                    except OSError:
                        pass


class RecursionErrorHandlingTest(unittest.TestCase):
    """MOCKED: deeply nested JSON must never raise uncaught RecursionError."""

    @staticmethod
    def _deep_json_str() -> str:
        # Deterministic across Python 3.11-3.14+ via loads_json_bounded(max_depth=64).
        return ("[" * 2000) + ("]" * 2000)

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

    def test_loads_json_bounded_depth_and_brackets_in_strings(self):
        # Brackets inside valid JSON strings must not trigger depth errors
        valid_str_brackets = '{"payload": "' + ("[" * 200) + '", "esc": "\\"' + ("{" * 200) + '\\""}'
        parsed = H.loads_json_bounded(valid_str_brackets)
        self.assertEqual(parsed["payload"], "[" * 200)
        self.assertEqual(parsed["esc"], '"' + ("{" * 200) + '"')

        # Depth 64 allowed; depth 65 rejected deterministically across Python 3.11-3.14
        at_limit = ("[" * H.MAX_JSON_DEPTH) + ("]" * H.MAX_JSON_DEPTH)
        self.assertIsInstance(H.loads_json_bounded(at_limit), list)
        over_limit = ("[" * (H.MAX_JSON_DEPTH + 1)) + ("]" * (H.MAX_JSON_DEPTH + 1))
        with self.assertRaises(RecursionError):
            H.loads_json_bounded(over_limit)

        # Unterminated string with repeated escaped quotes stays strictly O(N) (< 1.0s)
        for bad_payload in ('{"x": "' + (r'\"' * 50_000), r'\"' * 50_000):
            start = time.perf_counter()
            with self.assertRaises(H.json.JSONDecodeError):
                H.loads_json_bounded(bad_payload)
            self.assertLess(time.perf_counter() - start, 1.0)

    def test_redact_obj_handles_depth_2000_iteratively(self):
        # Directly constructed deep Python dicts/lists must never raise RecursionError
        leaf = {"token": "deep-secret-val", "name": "ok-leaf"}
        deep_dict = leaf
        for _ in range(2000):
            deep_dict = {"child": deep_dict}
        redacted = H.redact_obj(deep_dict)
        cur = redacted
        for _ in range(2000):
            cur = cur["child"]
        self.assertEqual(cur["token"], "[REDACTED]")
        self.assertEqual(cur["name"], "ok-leaf")
        # Original input was not mutated
        self.assertEqual(leaf["token"], "deep-secret-val")

        # Sensitive key at root propagates full redaction iteratively to depth 2000
        deep_under_secret: object = "plain-nested-val"
        for _ in range(2000):
            deep_under_secret = {"k": deep_under_secret}
        red_secret = H.redact_obj({"api_secret": deep_under_secret})
        cur2 = red_secret["api_secret"]
        for _ in range(2000):
            cur2 = cur2["k"]
        self.assertEqual(cur2, "[REDACTED]")

        # Deep list of depth 2000
        deep_list: object = "Bearer deep-list-token"
        for _ in range(2000):
            deep_list = [deep_list]
        red_list = H.redact_obj(deep_list)
        cur3 = red_list
        for _ in range(2000):
            cur3 = cur3[0]
        self.assertEqual(cur3, "Bearer [REDACTED]")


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

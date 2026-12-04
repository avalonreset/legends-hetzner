# SPDX-License-Identifier: MIT
"""Tree-level release-gate tests (mechanism fixtures + live tree).

Fixture secrets are built with J() so committed sources carry no
flaggable literals; only the temp-dir fixtures contain them.
"""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / "scripts" / "check_release.py"
BS = chr(92)


def J(*parts: str) -> str:
    return "".join(parts)


def run_gate(root: Path, *extra: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(GATE), "--root", str(root),
         "--format", "json", *extra],
        capture_output=True, text=True, timeout=120)
    return proc.returncode, json.loads(proc.stdout)


def fail_codes(payload: dict) -> set[str]:
    return {f["code"] for f in payload["findings"] if f["level"] == "FAIL"}


def _png(name: str, width: int, height: int) -> bytes:
    return struct.pack(">8sI4sII5s", b"\x89PNG\r\n\x1a\n", 13, b"IHDR",
                       width, height, b"\x08\x02\x00\x00\x00")


def _write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def write_clean_tree(root: Path) -> None:
    (root / "legends_hetzner").mkdir(parents=True)
    _write_lf(root / "legends_hetzner" / "__init__.py", '__version__ = "0.1.0"\n')
    _write_lf(
        root / "pyproject.toml",
        '[project]\nname="x"\nversion="0.1.0"\n'
        'requires-python=">=3.11"\nlicense="MIT"\n',
    )
    for name in (
        "README.md",
        "LICENSE",
        "NOTICE",
        "PRIVACY.md",
        "THIRD_PARTY_NOTICES.md",
        ".legends-module",
        ".legends-router-pin",
    ):
        _write_lf(root / name, "ok\n")
    _write_lf(
        root / "CITATION.cff",
        'cff-version: 1.2.0\ntitle: "legends-hetzner"\nversion: "0.1.0"\n',
    )
    _write_lf(root / ".gitignore", ".env\n*.pem\n*.key\n")
    _write_lf(
        root / "routes.json",
        json.dumps({"schema": "legends.routes/v1", "module": "legends-hetzner",
                    "version": "0.1.0", "routes": []}) + "\n",
    )
    (root / "docs").mkdir()
    _write_lf(root / "docs" / "AGENT-RECIPE.md", "# r\n")
    skill_dir = root / "skills" / "cto-legends"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_bytes(b"# skill\n")
    skill_digest = hashlib.sha256((skill_dir / "SKILL.md").read_bytes()).hexdigest()
    _write_lf(
        root / "docs" / "router-provenance.json",
        json.dumps({"sha256": skill_digest}) + "\n",
    )
    vault = root / "knowledge" / "hetzner" / "vault"
    vault.mkdir(parents=True)
    (vault / "index.md").write_bytes(b"# i\n")
    digest = hashlib.sha256((vault / "index.md").read_bytes()).hexdigest()
    pack = {"schema": "legends.knowledge-pack/v1",
            "module": "legends-hetzner", "version": "0.1.0",
            "entrypoint": "index.md",
            "files": [{"path": "index.md", "sha256": digest}]}
    _write_lf(root / "knowledge" / "hetzner" / "pack.json", json.dumps(pack) + "\n")
    flows = root / ".github" / "workflows"
    flows.mkdir(parents=True)
    _write_lf(flows / "checks.yml", "# fixture\n")
    assets = root / "assets"
    assets.mkdir()
    (assets / "banner.png").write_bytes(_png("b", 4096, 1024))
    (assets / "preview.png").write_bytes(_png("p", 1024, 256))
    (assets / "social-preview.png").write_bytes(_png("s", 1280, 640))


class TestGateMechanism(unittest.TestCase):
    def _fresh(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        write_clean_tree(root)
        return root

    def test_clean_tree_exit_zero(self):
        code, payload = run_gate(self._fresh())
        self.assertEqual(code, 0, payload["findings"])
        self.assertEqual(payload["fail"], 0)

    def test_missing_assets_fail(self):
        root = self._fresh()
        (root / "docs" / "AGENT-RECIPE.md").unlink()
        (root / "knowledge" / "hetzner" / "pack.json").unlink()
        (root / ".github" / "workflows" / "checks.yml").unlink()
        (root / "assets" / "banner.png").unlink()
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        codes = fail_codes(payload)
        for want in ("RECIPE_MISSING", "PACK_MANIFEST_MISSING",
                     "WORKFLOW_MISSING", "ASSET_MISSING"):
            self.assertIn(want, codes)

    def test_pack_hash_and_schema(self):
        root = self._fresh()
        _write_lf(root / "knowledge" / "hetzner" / "vault" / "index.md", "# tampered\n")
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        self.assertIn("PACK_HASH_MISMATCH", fail_codes(payload))
        root = self._fresh()
        manifest = root / "knowledge" / "hetzner" / "pack.json"
        _write_lf(manifest, '{"schema": "other"}\n')
        code, payload = run_gate(root)
        self.assertIn("PACK_SCHEMA", fail_codes(payload))

    def test_fingerprints_hit(self):
        root = self._fresh()
        _write_lf(
            root / "docs" / "leak.md",
            J("path ", "E:", BS, "sample-kit") + "\n"
            + J("mail sample.user", "@gmail.com") + "\n"
            + J("ip ", "10.9.", "9.9") + "\n"
            + J("tok ", "HCLOUD_TOKEN", "=", "sample-secret-1") + "\n",
        )
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        codes = fail_codes(payload)
        for want in ("FP_DRIVE_PATH", "FP_EMAIL", "FP_PRIVATE_IP",
                     "FP_TOKEN_VALUE"):
            self.assertIn(want, codes)

    def test_documentation_ranges_and_placeholders_pass(self):
        root = self._fresh()
        _write_lf(
            root / "docs" / "net.md",
            "example 203.0.113.7 and 169.254.169.254\n"
            + J("HCLOUD_TOKEN", "=", "<your", " token>") + "\n",
        )
        code, payload = run_gate(root)
        self.assertEqual(code, 0, payload["findings"])

    def test_public_identity_exempt(self):
        root = self._fresh()
        _write_lf(
            root / "docs" / "pub.md",
            "https://github.com/avalonreset/legends-hetzner\n"
            "Copyright (c) Benjamin Samar\n",
        )
        code, payload = run_gate(root)
        self.assertEqual(code, 0, payload["findings"])

    def test_broken_link_and_bad_json(self):
        root = self._fresh()
        _write_lf(root / "docs" / "a.md", "[x](nope.md)\n")
        _write_lf(root / "docs" / "bad.json", "{oops\n")
        code, payload = run_gate(root)
        codes = fail_codes(payload)
        self.assertIn("LINK_BROKEN", codes)
        self.assertIn("JSON_INVALID", codes)

    def test_routes_json_version_skew_caught(self):
        root = self._fresh()
        _write_lf(
            root / "routes.json",
            json.dumps({"schema": "legends.routes/v1", "version": "9.9.9", "routes": []}) + "\n",
        )
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        self.assertIn("VERSION_SKEW", fail_codes(payload))

    def test_pack_and_citation_version_skew_caught(self):
        root = self._fresh()
        pack_path = root / "knowledge" / "hetzner" / "pack.json"
        pack = json.loads(pack_path.read_text(encoding="utf-8"))
        pack["version"] = "9.9.9"
        _write_lf(pack_path, json.dumps(pack) + "\n")
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        self.assertIn("VERSION_SKEW", fail_codes(payload))

        root2 = self._fresh()
        _write_lf(
            root2 / "CITATION.cff",
            'cff-version: 1.2.0\ntitle: "legends-hetzner"\nversion: "9.9.9"\n',
        )
        code2, payload2 = run_gate(root2)
        self.assertEqual(code2, 1)
        self.assertIn("VERSION_SKEW", fail_codes(payload2))

    def test_crlf_line_ending_caught(self):
        root = self._fresh()
        (root / "docs" / "crlf.md").write_bytes(b"# title\r\nline\r\n")
        code, payload = run_gate(root)
        self.assertEqual(code, 1)
        self.assertIn("CRLF_LINE_ENDING", fail_codes(payload))

    def test_private_fingerprints_file(self):
        root = self._fresh()
        _write_lf(root / "docs" / "n.md", "SAMPLEHOUSE42\n")
        pats = root / "pats.txt"
        _write_lf(pats, "SAMPLEHOUSE\\d+ :: sample site pattern\n")
        code, payload = run_gate(root, "--fingerprints", str(pats))
        self.assertEqual(code, 1)
        self.assertIn("PRIV_SITE_MATCH", fail_codes(payload))
        code, _ = run_gate(root)
        self.assertEqual(code, 0)


class TestLiveTree(unittest.TestCase):
    def test_gate_green_on_release_tree(self):
        code, payload = run_gate(ROOT)
        self.assertEqual(code, 0, payload["findings"])
        self.assertEqual(payload["fail"], 0)

# SPDX-License-Identifier: MIT
"""Offline-first health checks plus an opt-in live probe."""

from __future__ import annotations

import re
import sys

from . import PROVISION_SUPPORT, TOOL, __version__
from .hcloud import (
    Auth,
    HCloudError,
    clamp_timeout,
    redact_text,
    require_live_auth,
    run,
    run_json,
    which_hcloud,
)

HCLOUD_SECURITY_FLOOR = (1, 70, 2)
HCLOUD_SECURITY_FLOOR_STR = "1.70.2"
HCLOUD_SECURITY_ADVISORY = "CVE-2026-111943"
HCLOUD_RECOMMENDED_MIN = (1, 72, 0)
HCLOUD_RECOMMENDED_MIN_STR = "1.72.0"
HCLOUD_LATEST_VERIFIED = "1.72.1"

_HCLOUD_VERSION_RE = re.compile(
    r"(?i)\bhcloud(?:\.exe)?\s+(?:version\s+)?v?(\d+)\.(\d+)\.(\d+)"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?(?=$|[^0-9A-Za-z._])"
)
_SEMVER_RE = re.compile(
    r"(?:^|[^0-9A-Za-z._])v?(\d+)\.(\d+)\.(\d+)"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?(?=$|[^0-9A-Za-z._])"
)


def parse_hcloud_version(version_text: str | None) -> tuple[int, int, int, str | None] | None:
    """Parse semantic version from `hcloud version` output."""
    if not version_text or not isinstance(version_text, str):
        return None
    first_line = version_text.strip().splitlines()[0] if version_text.strip() else ""
    if not first_line:
        return None
    match = _HCLOUD_VERSION_RE.search(first_line) or _SEMVER_RE.search(first_line)
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4) or None
    return (major, minor, patch, prerelease)


def _version_at_least(
    parsed: tuple[int, int, int, str | None],
    target: tuple[int, int, int],
) -> bool:
    major, minor, patch, prerelease = parsed
    core = (major, minor, patch)
    if core != target:
        return core > target
    # A prerelease (for example 1.70.2-rc1) sorts below the final 1.70.2 release.
    return prerelease is None


def assess_hcloud_version(
    version_text: str | None,
    *,
    hcloud_found: bool = True,
) -> tuple[dict, list[dict]]:
    """Evaluate `hcloud` version against security floor and recommended baseline.

    Returns `(version_check, warnings)`. Always non-fatal so offline readiness
    is never broken by an actionable upgrade warning.
    """
    base = {
        "detected": None,
        "security_floor": HCLOUD_SECURITY_FLOOR_STR,
        "security_advisory": HCLOUD_SECURITY_ADVISORY,
        "recommended_min": HCLOUD_RECOMMENDED_MIN_STR,
        "latest_verified": HCLOUD_LATEST_VERIFIED,
        "meets_security_floor": None,
        "meets_recommended": None,
    }
    if not hcloud_found:
        return ({"status": "missing", **base}, [])
    if version_text is None:
        return ({"status": "error", **base}, [])

    parsed = parse_hcloud_version(version_text)
    if parsed is None:
        safe_version = redact_text(version_text)
        warning = {
            "code": "HCLOUD_VERSION_UNPARSED",
            "severity": "warning",
            "detected": safe_version,
            "minimum_secure": HCLOUD_SECURITY_FLOOR_STR,
            "recommended": HCLOUD_LATEST_VERIFIED,
            "message": (
                f"Could not parse semantic version from hcloud output {safe_version!r}; "
                f"verify hcloud is at least v{HCLOUD_SECURITY_FLOOR_STR} "
                f"({HCLOUD_SECURITY_ADVISORY}) and preferably v{HCLOUD_RECOMMENDED_MIN_STR}+ "
                f"(latest verified v{HCLOUD_LATEST_VERIFIED})."
            ),
        }
        return ({"status": "unparsed", **base}, [warning])

    major, minor, patch, prerelease = parsed
    detected = f"{major}.{minor}.{patch}" + (f"-{prerelease}" if prerelease else "")
    meets_floor = _version_at_least(parsed, HCLOUD_SECURITY_FLOOR)
    meets_rec = _version_at_least(parsed, HCLOUD_RECOMMENDED_MIN)

    if not meets_floor:
        warning = {
            "code": "HCLOUD_SECURITY_FLOOR",
            "severity": "warning",
            "advisory": HCLOUD_SECURITY_ADVISORY,
            "detected": detected,
            "minimum_secure": HCLOUD_SECURITY_FLOOR_STR,
            "recommended": HCLOUD_LATEST_VERIFIED,
            "message": (
                f"hcloud {detected} is older than security floor v{HCLOUD_SECURITY_FLOOR_STR} "
                f"(Go {HCLOUD_SECURITY_ADVISORY}) and recommended v{HCLOUD_RECOMMENDED_MIN_STR}+ "
                f"(latest verified v{HCLOUD_LATEST_VERIFIED}). Upgrade hcloud via your platform "
                "installer or GitHub Releases checksums.txt."
            ),
        }
        return (
            {
                **base,
                "status": "below_security_floor",
                "detected": detected,
                "meets_security_floor": False,
                "meets_recommended": False,
            },
            [warning],
        )

    if not meets_rec:
        warning = {
            "code": "HCLOUD_UPDATE_RECOMMENDED",
            "severity": "warning",
            "detected": detected,
            "minimum_secure": HCLOUD_SECURITY_FLOOR_STR,
            "recommended": HCLOUD_LATEST_VERIFIED,
            "message": (
                f"hcloud {detected} meets the v{HCLOUD_SECURITY_FLOOR_STR} security floor "
                f"({HCLOUD_SECURITY_ADVISORY}) but is older than v{HCLOUD_RECOMMENDED_MIN_STR} "
                f"(latest verified v{HCLOUD_LATEST_VERIFIED}, adding server screenshot, local "
                "VNC port forwarding, and experimental Inference API support). Consider upgrading."
            ),
        }
        return (
            {
                **base,
                "status": "below_recommended",
                "detected": detected,
                "meets_security_floor": True,
                "meets_recommended": False,
            },
            [warning],
        )

    return (
        {
            **base,
            "status": "ok",
            "detected": detected,
            "meets_security_floor": True,
            "meets_recommended": True,
        },
        [],
    )


def offline(hcloud_bin: str = "hcloud", timeout: int | float | None = None) -> dict:
    """Offline checks: interpreter, binary presence, hcloud version and floor."""
    bounded = clamp_timeout(timeout if timeout is not None else 10)
    found = which_hcloud(hcloud_bin)
    version: str | None = None
    errors: list[dict] = []
    if found is None:
        errors.append({"code": "HCLOUD_NOT_FOUND", "message": "hcloud executable not found."})
    else:
        try:
            out = run(["version"], Auth(context=None, token_present=False, source="none"),
                      timeout=bounded, hcloud_bin=hcloud_bin)
            first = (out or "").strip().splitlines()[0] if out.strip() else "ok"
            version = redact_text(first)[:200]
        except HCloudError as exc:
            errors.append({"code": exc.code, "message": redact_text(str(exc))})
    version_check, warnings = assess_hcloud_version(version, hcloud_found=found is not None)
    return {
        "tool": TOOL,
        "version": __version__,
        "mode": "offline",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "python_ok": sys.version_info >= (3, 11),
        "hcloud_bin": (hcloud_bin or "hcloud").strip() or "hcloud",
        "hcloud_found": found is not None,
        "hcloud_version": version,
        "hcloud_version_parsed": version_check["detected"],
        "hcloud_version_check": version_check,
        "provision_support": PROVISION_SUPPORT,
        "warnings": warnings,
        "errors": errors,
    }


def live(auth: Auth, hcloud_bin: str = "hcloud",
         timeout: int | float | None = None) -> dict:
    """Live read-only probe on top of offline checks."""
    report = offline(hcloud_bin=hcloud_bin, timeout=timeout)
    report["mode"] = "live"
    report["auth_source"] = auth.source
    if auth.context:
        report["auth_context"] = auth.context
    try:
        require_live_auth(auth)
    except HCloudError as exc:
        report.setdefault("errors", []).append({"code": exc.code, "message": redact_text(str(exc))})
        report["live_ok"] = False
        return report
    try:
        data = run_json(["location", "list", "-o", "json"], auth,
                        timeout=timeout, hcloud_bin=hcloud_bin)
        if not isinstance(data, list):
            report.setdefault("errors", []).append({
                "code": "HCLOUD_BAD_JSON",
                "message": f"Unexpected location list shape: {type(data).__name__}.",
            })
            report["live_ok"] = False
            return report
        report["live_ok"] = True
        report["probe"] = {"command": "location list", "count": len(data)}
    except HCloudError as exc:
        entry: dict = {"code": exc.code, "message": redact_text(str(exc))}
        if exc.stderr:
            entry["detail"] = redact_text(exc.stderr)
        report.setdefault("errors", []).append(entry)
        report["live_ok"] = False
    return report

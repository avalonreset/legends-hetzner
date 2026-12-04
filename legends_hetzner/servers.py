# SPDX-License-Identifier: MIT
"""Immutable server plan files, live preflight, single-invocation create.

Uses location (datacenter is deprecated in hcloud 1.61.0). Create performs
one CLI invocation with no client-side retry; upstream hcloud HTTP retries
(if any) are outside this wrapper. Timeouts and ambiguous results are
reported as uncertain_* via readback, never as false success or false
no-resource.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import PROVISION_SUPPORT, TOOL, __version__
from .hcloud import (
    Auth,
    HCloudError,
    loads_json_bounded,
    redact_obj,
    redact_text,
    require_live_auth,
    run,
    run_json,
)

PLAN_VERSION = 1
PLAN_HASH_PREFIX = "sha256:"
DEFAULT_MAX_AGE_HOURS = 24
MAX_USERDATA_BYTES = 32768
MAX_PLAN_BYTES = 1_048_576  # 1 MB cap for plan JSON files

_NAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,61}[A-Za-z0-9])?$")
_IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HASH_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_DARWIN_SYSTEM_SYMLINKS = (Path("/var"), Path("/tmp"), Path("/etc"))
_REPARSE_TAG_NAME_SURROGATE = 0x20000000
_CFA_PROTECTED_FOLDERS = (
    "Desktop",
    "Documents",
    "Pictures",
    "Music",
    "Videos",
    "Favorites",
    "OneDrive",
)

# Official Hetzner Cloud retired system images unavailable for new orders.
RETIRED_SYSTEM_IMAGES: dict[str, dict[str, str]] = {
    "debian-11": {
        "image": "debian-11",
        "retired_date": "2026-11-30",
        "replacement": "debian-12, debian-13, or ubuntu-24.04",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-30-debian-11-image-is-unavailable-for-new-orders",
        "reason": "Image 'debian-11' is unavailable for new Hetzner Cloud server orders since 2026-11-30.",
    },
    "45557056": {
        "image": "debian-11",
        "retired_date": "2026-11-30",
        "replacement": "debian-12, debian-13, or ubuntu-24.04",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-30-debian-11-image-is-unavailable-for-new-orders",
        "reason": "Image ID 45557056 (debian-11 x86) is unavailable for new Hetzner Cloud server orders since 2026-11-30.",
    },
    "103907373": {
        "image": "debian-11",
        "retired_date": "2026-11-30",
        "replacement": "debian-12, debian-13, or ubuntu-24.04",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-30-debian-11-image-is-unavailable-for-new-orders",
        "reason": "Image ID 103907373 (debian-11 arm) is unavailable for new Hetzner Cloud server orders since 2026-11-30.",
    },
}

# Deprecated system images still orderable temporarily until removal date.
DEPRECATED_SYSTEM_IMAGES: dict[str, dict[str, str]] = {
    "fedora-43": {
        "image": "fedora-43",
        "deprecated_date": "2026-11-12",
        "unavailable_after": "2027-02-09",
        "replacement": "fedora-44 or fedora-45",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-12-fedora-43-image-is-deprecated",
        "reason": "Image 'fedora-43' was deprecated on 2026-11-12 and will be unavailable for new orders after 2027-02-09.",
    },
    "342035601": {
        "image": "fedora-43",
        "deprecated_date": "2026-11-12",
        "unavailable_after": "2027-02-09",
        "replacement": "fedora-44 or fedora-45",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-12-fedora-43-image-is-deprecated",
        "reason": "Image ID 342035601 (fedora-43 x86) was deprecated on 2026-11-12 and will be unavailable for new orders after 2027-02-09.",
    },
    "342035605": {
        "image": "fedora-43",
        "deprecated_date": "2026-11-12",
        "unavailable_after": "2027-02-09",
        "replacement": "fedora-44 or fedora-45",
        "changelog_url": "https://docs.hetzner.cloud/changelog#2026-11-12-fedora-43-image-is-deprecated",
        "reason": "Image ID 342035605 (fedora-43 arm) was deprecated on 2026-11-12 and will be unavailable for new orders after 2027-02-09.",
    },
}


def _norm_numeric(value: str) -> str:
    cleaned = (value or "").strip()
    if cleaned.isascii() and cleaned.isdigit():
        return cleaned.lstrip("0") or "0"
    return cleaned


def _item_id_str(item: dict) -> str:
    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, bool):
        return ""
    return _norm_numeric(str(raw_id))


def check_image_lifecycle(image: str | None) -> dict[str, str] | None:
    """Return structured lifecycle guard/warning for retired or deprecated system images."""
    key = (image or "").strip().lower() if isinstance(image, str) else ""
    if not key:
        return None
    key = _norm_numeric(key)
    if key in RETIRED_SYSTEM_IMAGES:
        return {"code": "IMAGE_UNAVAILABLE", "severity": "error", **RETIRED_SYSTEM_IMAGES[key]}
    if key in DEPRECATED_SYSTEM_IMAGES:
        return {"code": "IMAGE_DEPRECATED", "severity": "warning", **DEPRECATED_SYSTEM_IMAGES[key]}
    return None


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _is_reparse_link(candidate: Path, st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    if bool(getattr(st, "st_reparse_tag", 0) & _REPARSE_TAG_NAME_SURROGATE):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            if is_junction(candidate):
                return True
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
                raise
    try:
        if candidate.is_symlink():
            return True
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
            raise
    return False


def check_no_symlink_chain(path: Path, exc_cls, code: str, message: str) -> None:
    """Reject symlink/reparse targets across the full ancestor chain.

    Walks top-down before lexical collapse (preserving unnormalized `..`
    components) and again after lexical collapse when `..` is present.
    Exempts standard macOS system root symlinks (/var, /tmp, /etc).
    Fails closed on stat errors other than ENOENT/ENOTDIR.
    """
    current = path.expanduser()
    if not current.is_absolute():
        if current.drive and current.drive.lower() != Path.cwd().drive.lower():
            base = Path(os.path.abspath(current.drive + "."))
            current = base / str(current)[len(current.drive):]
        else:
            current = Path.cwd() / current
    chains: list[Path] = [current]
    if ".." in current.parts:
        collapsed = Path(os.path.normpath(str(current)))
        if collapsed != current:
            chains.append(collapsed)
    for target in chains:
        for candidate in (*reversed(target.parents), target):
            if sys.platform == "darwin" and candidate in _DARWIN_SYSTEM_SYMLINKS:
                continue
            try:
                st = os.lstat(candidate)
                is_link = _is_reparse_link(candidate, st)
            except OSError as exc:
                if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                    continue
                raise exc_cls(code, message) from None
            if is_link:
                raise exc_cls(code, message)


def check_not_cfa_protected(path: Path, exc_cls, code: str) -> None:
    """Refuse writing into Windows Controlled Folder Access (CFA) directories."""
    if sys.platform != "win32":
        return
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    roots: list[tuple[str, Path]] = []
    for env_key in ("USERPROFILE", "OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            try:
                roots.append((env_key, Path(val).resolve()))
            except OSError:
                roots.append((env_key, Path(val)))
    protected_lower = {f.lower() for f in _CFA_PROTECTED_FOLDERS}
    for env_key, root in roots:
        root_name = root.name.lower()
        if (
            env_key.lower().startswith("onedrive")
            or root_name == "onedrive"
            or root_name.startswith("onedrive - ")
        ):
            if resolved == root or root in resolved.parents:
                raise exc_cls(
                    code,
                    f"Refusing to write inside Windows Controlled Folder Access path: {path}",
                )
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        if rel.parts:
            first = rel.parts[0].lower()
            if first in protected_lower or first.startswith("onedrive - "):
                raise exc_cls(
                    code,
                    f"Refusing to write inside Windows Controlled Folder Access path: {path}",
                )


def _read_bounded_bytes(path: Path, max_bytes: int, exc_cls, not_found_code: str, invalid_code: str, label: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        raise exc_cls(not_found_code, f"{label} not found: {path}.") from None
    except OSError as exc:
        raise exc_cls(invalid_code, f"{label} unreadable: {exc}.") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise exc_cls(invalid_code, f"{label} must be a regular file: {path}.")
        if st.st_size > max_bytes:
            raise exc_cls(invalid_code, f"{label} exceeds {max_bytes} bytes.")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise exc_cls(invalid_code, f"{label} exceeds {max_bytes} bytes.")
        return b"".join(chunks)
    finally:
        os.close(fd)


class PlanError(HCloudError):
    pass


class PreflightBlocked(HCloudError):
    def __init__(self, message: str, checks: list[dict]):
        super().__init__("PREFLIGHT_BLOCKED", message)
        self.checks = checks


class CreateError(HCloudError):
    pass


class UncertainError(HCloudError):
    def __init__(self, code: str, message: str, readback: dict | None = None):
        super().__init__(code, message)
        self.readback = readback or {}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plan_hash_of(payload: dict) -> str:
    return PLAN_HASH_PREFIX + _sha_hex(canonical_json(payload).encode("utf-8"))


def validate_name(name: str) -> str:
    value = (name or "").strip()
    if not value or not _NAME_RE.match(value):
        raise PlanError("PLAN_INVALID", f"Invalid server name: {value!r}.")
    return value


def validate_identifier(value: str, field: str) -> str:
    cleaned = (value or "").strip() if isinstance(value, str) else ""
    if not cleaned or not _IDENT_RE.match(cleaned):
        raise PlanError("PLAN_INVALID", f"Invalid {field}: {value!r}.")
    return cleaned


def validate_context_name(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = (value if isinstance(value, str) else "").strip()
    if not cleaned:
        return None
    if not _CONTEXT_RE.match(cleaned):
        raise PlanError("PLAN_INVALID", f"Invalid context name: {value!r}.")
    return cleaned


def validate_user_data(data: bytes) -> str:
    if len(data) > MAX_USERDATA_BYTES:
        raise PlanError("USERDATA_INVALID",
                        f"user-data exceeds {MAX_USERDATA_BYTES} bytes.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise PlanError("USERDATA_INVALID", "user-data must be UTF-8 text.") from None
    stripped = text.lstrip()
    if not stripped.startswith("#cloud-config") and not stripped.startswith("#!/"):
        raise PlanError("USERDATA_INVALID",
                        "user-data must start with #cloud-config or #!/.")
    return text


def _parse_labels(pairs: list[str] | None) -> dict[str, str]:
    labels: dict[str, str] = {}
    for item in pairs or []:
        if not isinstance(item, str) or "=" not in item:
            raise PlanError("PLAN_INVALID", f"Invalid --label (want k=v): {item!r}.")
        key, value = item.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not value or not _IDENT_RE.match(key) or not _IDENT_RE.match(value):
            raise PlanError("PLAN_INVALID", f"Invalid --label (want k=v): {item!r}.")
        labels[key] = value
    return labels


def create_plan(name: str, server_type: str, location: str, image: str,
                ssh_keys: list[str], user_data_path: str | None = None,
                labels: list[str] | None = None,
                planned_context: str | None = None) -> dict:
    raw_keys = [k.strip() for k in (ssh_keys or []) if isinstance(k, str) and k.strip()]
    if not raw_keys:
        raise PlanError("PLAN_INVALID", "At least one --ssh-key is required.")
    keys = sorted({validate_identifier(k, "ssh_key") for k in raw_keys})
    binding = validate_context_name(planned_context)
    st_val = (server_type or "").strip()
    loc_val = (location or "").strip()
    img_val = (image or "").strip()
    if not st_val or not loc_val or not img_val:
        raise PlanError("PLAN_INVALID", "type, location, and image are required.")
    img_clean = validate_identifier(img_val, "image")
    lifecycle = check_image_lifecycle(img_clean)
    if lifecycle and lifecycle["code"] == "IMAGE_UNAVAILABLE":
        raise PlanError(
            "IMAGE_UNAVAILABLE",
            f"{lifecycle['reason']} Choose a supported image such as {lifecycle['replacement']}.",
        )
    payload: dict = {
        "version": PLAN_VERSION,
        "tool": TOOL,
        "name": validate_name(name),
        "server_type": validate_identifier(st_val, "server_type"),
        "location": validate_identifier(loc_val, "location"),
        "image": img_clean,
        "ssh_keys": keys,
        "planned_context": binding,
        "user_data": None,
        "user_data_sha256": None,
        "labels": _parse_labels(labels),
        "created_at": utcnow_iso(),
        "tool_version": __version__,
    }
    if user_data_path:
        ud_path = Path(user_data_path)
        check_no_symlink_chain(
            ud_path, PlanError, "USERDATA_INVALID", "Refusing symlinked --user-data path."
        )
        raw = _read_bounded_bytes(
            ud_path,
            MAX_USERDATA_BYTES,
            PlanError,
            "USERDATA_INVALID",
            "USERDATA_INVALID",
            "user-data",
        )
        text = validate_user_data(raw)
        payload["user_data"] = text
        payload["user_data_sha256"] = PLAN_HASH_PREFIX + _sha_hex(raw)
    return {"plan": payload, "plan_hash": plan_hash_of(payload)}


def write_plan_file(plan_obj: dict, out_path: str, *, overwrite: bool = False) -> str:
    target = Path(out_path).expanduser()
    check_no_symlink_chain(
        target, PlanError, "PLAN_INVALID", f"Refusing symlinked plan output path: {target}."
    )
    check_not_cfa_protected(target, PlanError, "PLAN_INVALID")
    if not overwrite and target.exists():
        raise PlanError("PLAN_EXISTS", f"Refusing to overwrite plan file: {target}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    check_no_symlink_chain(
        target, PlanError, "PLAN_INVALID", f"Refusing symlinked plan output path: {target}."
    )
    encoded = (json.dumps(plan_obj, indent=2) + "\n").encode("utf-8")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | (os.O_TRUNC if overwrite else os.O_EXCL)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(str(target), flags, 0o600)
    except FileExistsError:
        raise PlanError("PLAN_EXISTS", f"Refusing to overwrite plan file: {target}.") from None
    except OSError as exc:
        raise PlanError("PLAN_INVALID", f"Cannot write plan file {target}: {exc}.") from None
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)
    return str(target)


def load_plan(plan_path: str, expected_hash: str | None = None,
              max_age_hours: float | None = DEFAULT_MAX_AGE_HOURS) -> tuple[dict, str]:
    source = Path(plan_path)
    check_no_symlink_chain(
        source, PlanError, "PLAN_INVALID", f"Refusing symlinked plan file: {plan_path}."
    )
    raw_bytes = _read_bounded_bytes(
        source, MAX_PLAN_BYTES, PlanError, "PLAN_NOT_FOUND", "PLAN_INVALID", "Plan file"
    )
    try:
        raw = raw_bytes.decode("utf-8")
        obj = loads_json_bounded(raw, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        raise PlanError("PLAN_INVALID", f"Plan file unreadable: {exc}.") from None
    payload = obj.get("plan") if isinstance(obj, dict) else None
    embedded = obj.get("plan_hash") if isinstance(obj, dict) else None
    if not isinstance(payload, dict) or not isinstance(embedded, str):
        raise PlanError("PLAN_INVALID", "Plan file must contain {plan, plan_hash}.")
    if payload.get("version") != PLAN_VERSION:
        raise PlanError("PLAN_VERSION", "Unsupported plan version.")
    if plan_hash_of(payload) != embedded:
        raise PlanError("PLAN_TAMPERED", "Plan file was modified after review (hash mismatch).")
    # None skips approval comparison (preflight only). Create must pass a
    # nonempty formatted sha256; empty string never bypasses.
    if expected_hash is not None:
        want = expected_hash.strip() if isinstance(expected_hash, str) else ""
        if not _HASH_RE.match(want):
            raise PlanError("PLAN_HASH_MISMATCH",
                            "Given --plan-hash must be nonempty sha256:<64 hex>.")
        if want != embedded:
            raise PlanError("PLAN_HASH_MISMATCH",
                            "Given --plan-hash does not match the reviewed plan.")
    validate_name(str(payload.get("name") or ""))
    validate_identifier(str(payload.get("server_type") or ""), "server_type")
    validate_identifier(str(payload.get("location") or ""), "location")
    validate_identifier(str(payload.get("image") or ""), "image")
    if payload.get("planned_context") is not None:
        validate_context_name(str(payload.get("planned_context")))
    ssh_keys = payload.get("ssh_keys")
    if not isinstance(ssh_keys, list) or not ssh_keys:
        raise PlanError("PLAN_INVALID", "Plan has no SSH keys.")
    for k in ssh_keys:
        if not isinstance(k, str):
            raise PlanError("PLAN_INVALID", "Invalid SSH key entry in plan.")
        validate_identifier(k, "ssh_key")
    labels_obj = payload.get("labels")
    if labels_obj is not None:
        if not isinstance(labels_obj, dict):
            raise PlanError("PLAN_INVALID", "Plan labels must be an object.")
        for lk, lv in labels_obj.items():
            if not isinstance(lk, str) or not isinstance(lv, str):
                raise PlanError("PLAN_INVALID", "Plan labels must be string key/value pairs.")
            validate_identifier(lk, "label key")
            validate_identifier(lv, "label value")
    user_data = payload.get("user_data")
    digest = payload.get("user_data_sha256")
    if user_data is not None:
        if not isinstance(user_data, str) or not isinstance(digest, str):
            raise PlanError("PLAN_TAMPERED", "user-data digest block is malformed.")
        raw_ud = user_data.encode("utf-8")
        actual = PLAN_HASH_PREFIX + _sha_hex(raw_ud)
        if actual != digest:
            raise PlanError("PLAN_TAMPERED", "user-data digest mismatch (tampered plan).")
        validate_user_data(raw_ud)
    elif digest is not None:
        raise PlanError("PLAN_TAMPERED", "user-data digest present without user-data.")
    try:
        created = datetime.fromisoformat(str(payload.get("created_at", "")).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise PlanError("PLAN_INVALID", "Plan created_at is invalid.") from None
    if created.tzinfo is None:
        raise PlanError("PLAN_INVALID", "Plan created_at must be timezone-aware.")
    try:
        limit = DEFAULT_MAX_AGE_HOURS if max_age_hours is None else float(max_age_hours)
    except (ValueError, TypeError):
        raise PlanError("PLAN_INVALID", "max-plan-age must be a number.") from None
    if not math.isfinite(limit) or limit <= 0:
        raise PlanError("PLAN_INVALID", "max-plan-age must be finite and positive.")
    try:
        age_hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600.0
    except TypeError:
        raise PlanError("PLAN_INVALID", "Plan created_at is invalid.") from None
    if age_hours > limit:
        raise PlanError("PLAN_STALE", f"Plan is {age_hours:.1f}h old (limit {limit}h); re-plan and re-review.")
    if age_hours < -1:
        raise PlanError("PLAN_INVALID", "Plan created_at is in the future.")
    return payload, embedded


def enforce_planned_context(payload: dict, auth: Auth) -> None:
    """Fail if the active project selection differs from the reviewed plan."""
    binding = (payload.get("planned_context") or "").strip() or None
    active = (auth.context or "").strip() or None
    if binding:
        if active != binding:
            raise PlanError(
                "PLAN_CONTEXT_MISMATCH",
                f"Plan was reviewed for context {binding!r}; active is {active!r}.",
            )
    elif active:
        raise PlanError(
            "PLAN_CONTEXT_MISMATCH",
            "Plan was reviewed without a named context (token mode); "
            f"active context is {active!r}. Re-plan with --context to bind it.",
        )


def validate_receipt_path(receipt_path: str | None, *, overwrite: bool = False) -> None:
    """Prove the receipt is writable before any cloud write."""
    if not receipt_path:
        return
    target = Path(receipt_path).expanduser()
    check_no_symlink_chain(
        target, CreateError, "RECEIPT_PATH_INVALID", f"Refusing symlinked receipt path: {target}."
    )
    check_not_cfa_protected(target, CreateError, "RECEIPT_PATH_INVALID")
    if not overwrite and target.exists():
        raise CreateError("RECEIPT_EXISTS", f"Refusing to overwrite receipt: {target}.")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CreateError("RECEIPT_PATH_INVALID", f"Receipt dir not writable: {exc}.") from None
    check_no_symlink_chain(
        target, CreateError, "RECEIPT_PATH_INVALID", f"Refusing symlinked receipt path: {target}."
    )
    probe = target.parent / f".lh-receipt-probe-{os.getpid()}-{os.urandom(8).hex()}"
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    created = False
    fd: int | None = None
    try:
        fd = os.open(str(probe), flags, 0o600)
        created = True
        os.write(fd, b"ok")
    except OSError as exc:
        raise CreateError("RECEIPT_PATH_INVALID", f"Receipt path not writable: {exc}.") from None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if created:
            try:
                probe.unlink()
            except OSError:
                pass


def _names(items: list, *fields: str) -> set[str]:
    out: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        for field in fields:
            value = item.get(field)
            if isinstance(value, str) and value:
                out.add(value)
            elif isinstance(value, int) and field == "id":
                out.add(str(value))
    return out


def _find(items: list, value: str, *, case_insensitive: bool = True) -> dict | None:
    want = (value or "").strip()
    if not want:
        return None
    want_num = _norm_numeric(want)
    # Exact name or normalized numeric ID match first.
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = _item_id_str(item)
        if item.get("name") == want or (item_id and item_id == want_num):
            return item
    if not case_insensitive:
        return None
    want_lower = want.lower()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, str) and name.lower() == want_lower:
            return item
    return None


def _find_image(images: list, value: str, type_arch: str | None) -> dict | None:
    """Select image by name/id; on duplicate names prefer type arch.

    Observed: ubuntu-24.04 ships as two same-name records (x86, arm).
    First-match yields false arch mismatch for cax (arm) types. An exact
    numeric ID pins that record and may fail incompatible, as it should.
    """
    want = (value or "").strip()
    if not want:
        return None
    want_num = _norm_numeric(want)
    want_lower = want.lower()
    candidates = [
        i for i in images
        if isinstance(i, dict)
        and (i.get("name") == want or (_item_id_str(i) and _item_id_str(i) == want_num))
    ]
    if not candidates:
        candidates = [
            i for i in images
            if isinstance(i, dict)
            and isinstance(i.get("name"), str)
            and i.get("name").lower() == want_lower
        ]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    exact = [i for i in candidates if _item_id_str(i) and _item_id_str(i) == want_num]
    if exact:
        return exact[0]
    if type_arch:
        for item in candidates:
            if str(item.get("architecture", "") or "").strip().lower() == type_arch:
                return item
    return candidates[0]


def _location_entry_matches(entry: dict, want: str) -> bool:
    """Match hcloud 1.61 ({id,name}) and newer ({location,...}) shapes."""
    if not isinstance(entry, dict):
        return False
    target = (want or "").strip()
    if not target:
        return False
    target_lower = target.lower()
    target_num = _norm_numeric(target)
    for field in ("location", "name"):
        val = entry.get(field)
        if isinstance(val, str) and val.strip().lower() == target_lower:
            return True
    entry_id = _item_id_str(entry)
    return bool(entry_id and entry_id == target_num)


def _is_deprecated(obj: dict) -> bool:
    # Current schema: deprecation object (image.deprecation,
    # server_type.locations[].deprecation). Legacy boolean tolerated.
    dep = obj.get("deprecation")
    if isinstance(dep, dict):
        return bool(dep)
    if dep is not None:
        return True
    return bool(obj.get("deprecated", False))


def preflight(payload: dict, auth: Auth, hcloud_bin: str = "hcloud",
              timeout: int | float | None = None, runner_json=None,
              *, require_known_availability: bool = False,
              allow_unavailable: bool = False) -> dict:
    """Live read-only checks; no writes."""
    if runner_json is None:
        runner_json = run_json
    require_live_auth(auth)
    enforce_planned_context(payload, auth)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": redact_text(detail)})

    def probe(argv: list[str], what: str) -> list:
        raw = runner_json(argv, auth, timeout=timeout, hcloud_bin=hcloud_bin)
        if not isinstance(raw, list):
            raise HCloudError("HCLOUD_BAD_JSON",
                              f"Unexpected {what} JSON shape: {type(raw).__name__}; "
                              f"refusing false pass.")
        return raw

    server_list = probe(["server", "list", "-o", "json"], "server list")
    taken = payload["name"] in _names(server_list, "name")
    check("name_available", not taken,
          f"name {payload['name']!r} already exists." if taken else f"name {payload['name']!r} is free.")

    type_list = probe(["server-type", "list", "-o", "json"], "server-type list")
    type_obj = _find(type_list, payload["server_type"])
    check("server_type_exists", type_obj is not None,
          f"type {payload['server_type']!r} {'found' if type_obj else 'missing'}.")

    location_list = probe(["location", "list", "-o", "json"], "location list")
    ok = _find(location_list, payload["location"]) is not None
    check("location_exists", ok, f"location {payload['location']!r} {'found' if ok else 'missing'}.")

    image_list = probe(["image", "list", "-o", "json"], "image list")
    _early_type_arch = ""
    if type_obj is not None:
        _early_type_arch = str(type_obj.get("architecture", "") or "").strip().lower() or ""
    image_obj = _find_image(image_list, payload["image"], _early_type_arch or None)
    check("image_exists", image_obj is not None,
          f"image {payload['image']!r} {'found' if image_obj else 'missing'}.")

    key_list = probe(["ssh-key", "list", "-o", "json"], "ssh-key list")
    missing = [k for k in payload.get("ssh_keys", []) if _find(key_list, k, case_insensitive=False) is None]
    check("ssh_keys_exist", not missing,
          f"missing ssh-keys: {', '.join(missing)}." if missing else f"{len(payload.get('ssh_keys', []))} ssh-key(s) found.")

    # Location support + availability from server_type.locations[].
    # hcloud 1.61: [{id,name,deprecation}]; newer adds available/recommended.
    loc_entry: dict | None = None
    loc_data_note: str | None = None
    if type_obj is None:
        check("location_supported", False, "type missing; cannot check location support.")
    else:
        locs = type_obj.get("locations")
        if not isinstance(locs, list):
            loc_data_note = ("support data missing (no locations[]); "
                             "cannot verify support; blocking.")
            check("location_supported", False, loc_data_note)
        else:
            for entry in locs:
                if _location_entry_matches(entry, payload["location"]):
                    loc_entry = entry
                    break
            if loc_entry is None:
                check("location_supported", False,
                      f"type {payload['server_type']!r} does not support location {payload['location']!r}.")
            else:
                check("location_supported", True,
                      f"type {payload['server_type']!r} supports {payload['location']!r}.")

    if loc_entry is not None:
        avail = loc_entry.get("available")
        if avail is False:
            if allow_unavailable:
                check("location_available", True,
                      f"location {payload['location']!r} reports catalog available=false for "
                      f"{payload['server_type']!r}, bypassed via --allow-unavailable to attempt "
                      f"direct API placement.")
            else:
                check("location_available", False,
                      f"location {payload['location']!r} reports available=false for "
                      f"{payload['server_type']!r} (no capacity; pass --allow-unavailable to "
                      f"attempt direct API placement anyway).")
        elif avail is True:
            check("location_available", True,
                  "available=true is capacity indication, not guarantee.")
        elif require_known_availability and not allow_unavailable:
            check("location_available", False,
                  "availability unknown (hcloud without available field); "
                  "snipe requires confirmed available=true capacity.")
        else:
            check("location_available", True,
                  "availability unknown (hcloud without available field); "
                  "assuming supported, capacity indication unavailable.")
        if _is_deprecated(loc_entry):
            check("location_not_deprecated", False,
                  f"type {payload['server_type']!r} is deprecated in {payload['location']!r}.")
        else:
            check("location_not_deprecated", True, "type/location not deprecated.")
    elif loc_data_note is not None:
        check("location_available", False, loc_data_note)
        check("location_not_deprecated", False, loc_data_note)

    warnings: list[dict] = []
    seen_warnings: set[tuple[str, str]] = set()
    lifecycle_candidates: list[str] = [str(payload.get("image") or "")]
    if image_obj is not None:
        if image_obj.get("name"):
            lifecycle_candidates.append(str(image_obj.get("name")))
        if image_obj.get("id") is not None:
            lifecycle_candidates.append(str(image_obj.get("id")))
    retired_notice: dict[str, str] | None = None
    deprecated_notice: dict[str, str] | None = None
    for candidate in lifecycle_candidates:
        notice = check_image_lifecycle(candidate)
        if notice is None:
            continue
        wkey = (notice["code"], notice["image"])
        if wkey not in seen_warnings:
            seen_warnings.add(wkey)
            warnings.append(notice)
        if notice["code"] == "IMAGE_UNAVAILABLE" and retired_notice is None:
            retired_notice = notice
        elif notice["code"] == "IMAGE_DEPRECATED" and deprecated_notice is None:
            deprecated_notice = notice

    if retired_notice is not None:
        check(
            "image_not_deprecated",
            False,
            f"{retired_notice['reason']} Choose a supported image such as {retired_notice['replacement']}.",
        )
    elif deprecated_notice is not None:
        check(
            "image_not_deprecated",
            False,
            f"{deprecated_notice['reason']} Choose a supported image such as {deprecated_notice['replacement']}.",
        )
    elif image_obj is not None:
        if _is_deprecated(image_obj):
            check("image_not_deprecated", False, f"image {payload['image']!r} is deprecated.")
        else:
            check("image_not_deprecated", True, "image not deprecated.")
    else:
        check("image_not_deprecated", False, "image missing; cannot check deprecation.")

    if type_obj is not None and image_obj is not None:
        type_arch = str(type_obj.get("architecture", "") or "").strip().lower()
        image_arch = str(image_obj.get("architecture", "") or "").strip().lower()
        if not type_arch or not image_arch:
            check("arch_compatible", False,
                  "architecture unknown (missing type/image architecture); blocking.")
        elif type_arch == image_arch:
            check("arch_compatible", True, f"architecture {type_arch} matches.")
        else:
            check("arch_compatible", False,
                  f"architecture mismatch: type {type_arch} vs image {image_arch}.")
    else:
        check("arch_compatible", False, "type or image missing; cannot check architecture.")

    failures = [c for c in checks if not c["ok"]]
    return {"passed": not failures, "checks": checks, "failures": failures, "warnings": warnings}


def _field_matches(obj_val, want: str) -> bool | None:
    """True if matches, False if present-but-different, None if absent."""
    if obj_val is None or obj_val == "":
        return None
    want_s = str(want).strip()
    want_low = want_s.lower()
    want_num = _norm_numeric(want_s)
    if isinstance(obj_val, dict):
        name = obj_val.get("name")
        oid = _item_id_str(obj_val)
        has_name = name not in (None, "")
        if not has_name and not oid:
            return None
        if has_name and str(name).strip().lower() == want_low:
            return True
        if oid and oid == want_num:
            return True
        return False
    val_s = str(obj_val).strip()
    return val_s.lower() == want_low or _norm_numeric(val_s) == want_num


def _readback(selector: str, auth: Auth, hcloud_bin: str,
              timeout: int | float | None, runner_json,
              expected_id=None, expected_name: str | None = None,
              payload: dict | None = None) -> dict:
    """Confirm a server via describe; validate id/name and plan fields.

    Direct shape {id,name,...} and nested {server:{...}} both checked;
    nested alone never counts without id/name match. Invalid shapes stay
    unknown (found None), never false missing.
    """
    sel = (selector or "").strip() if isinstance(selector, str) else ""
    if not sel or not _IDENT_RE.match(sel):
        return {
            "ok": False,
            "found": None,
            "detail": f"Invalid selector {selector!r}; refusing describe.",
        }
    try:
        data = runner_json(["server", "describe", "-o", "json", "--", sel], auth,
                           timeout=timeout, hcloud_bin=hcloud_bin)
    except HCloudError as exc:
        return {"ok": False, "found": None, "detail": redact_text(str(exc))}
    obj = None
    if isinstance(data, dict):
        nested = data.get("server")
        obj = nested if isinstance(nested, dict) else data
    if not isinstance(obj, dict) or not obj:
        return {"ok": False, "found": None,
                "detail": f"describe {selector!r} returned unexpected shape."}
    if expected_id is not None and str(obj.get("id", "")) != str(expected_id):
        return {"ok": True, "found": False,
                "detail": f"describe id {obj.get('id')!r} != expected {expected_id!r}."}
    if expected_name is not None and obj.get("name") != expected_name:
        return {"ok": True, "found": False,
                "detail": f"describe name {obj.get('name')!r} != expected {expected_name!r}."}
    if payload is not None:
        mismatches: list[str] = []
        for plan_key, obj_keys in (("server_type", ("server_type", "type")),
                                   ("location", ("location",)),
                                   ("image", ("image",))):
            want = payload.get(plan_key)
            if not want:
                continue
            result: bool | None = None
            for key in obj_keys:
                if key in obj:
                    result = _field_matches(obj.get(key), str(want))
                    break
            if result is False:
                mismatches.append(f"{plan_key} {obj.get(obj_keys[0])!r} != {want!r}")
        if mismatches:
            return {"ok": True, "found": False,
                    "detail": "plan mismatch: " + "; ".join(mismatches) + "."}
    label = expected_name or (str(expected_id) if expected_id is not None else selector)
    return {"ok": True, "found": True, "detail": f"server {label!r} confirmed."}


def _receipt(payload: dict, plan_hash: str, status: str, dry_run: bool,
             preflight_result: dict | None, server: dict | None,
             error: str | None, readback: dict | None, auth: Auth,
             snipe_meta: dict | None = None) -> dict:
    raw = {
        "tool": TOOL,
        "version": __version__,
        "created_at": utcnow_iso(),
        "plan_hash": plan_hash,
        "plan_name": payload.get("name"),
        "user_data_sha256": payload.get("user_data_sha256"),
        "status": status,
        "dry_run": dry_run,
        "preflight": preflight_result,
        "server": server,
        "error": error,
        "readback": readback,
        "auth_source": auth.source if not auth.context else f"context:{auth.context}",
        "provision_support": PROVISION_SUPPORT,
    }
    if snipe_meta is not None:
        raw["snipe"] = snipe_meta
    return redact_obj(raw)


def _write_receipt_file(receipt: dict, receipt_path: str | None, *, overwrite: bool = False) -> str | None:
    if not receipt_path:
        return None
    target = Path(receipt_path).expanduser()
    check_no_symlink_chain(
        target, CreateError, "RECEIPT_PATH_INVALID", f"Refusing symlinked receipt path: {target}."
    )
    check_not_cfa_protected(target, CreateError, "RECEIPT_PATH_INVALID")
    if not overwrite and target.exists():
        raise CreateError("RECEIPT_EXISTS", f"Refusing to overwrite receipt: {target}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    check_no_symlink_chain(
        target, CreateError, "RECEIPT_PATH_INVALID", f"Refusing symlinked receipt path: {target}."
    )
    encoded = (json.dumps(receipt, indent=2) + "\n").encode("utf-8")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | (os.O_TRUNC if overwrite else os.O_EXCL)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(str(target), flags, 0o600)
    except FileExistsError:
        raise CreateError("RECEIPT_EXISTS", f"Refusing to overwrite receipt: {target}.") from None
    except OSError as exc:
        raise CreateError("RECEIPT_PATH_INVALID", f"Cannot write receipt {target}: {exc}.") from None
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)
    return str(target)


def _uncertain_status(readback: dict) -> str:
    if readback.get("found") is True:
        return "uncertain_exists"
    if readback.get("found") is None:
        return "uncertain_unknown"
    return "uncertain_missing"


def create_from_plan(plan_path: str, expected_hash: str, approve: bool, dry_run: bool,
                     receipt_path: str | None, max_age_hours: float | None,
                     auth: Auth, hcloud_bin: str = "hcloud",
                     timeout: int | float | None = None,
                     runner_json=None, runner=None,
                     *, allow_unavailable: bool = False,
                     _preverified_flight: dict | None = None,
                     _snipe_meta: dict | None = None) -> dict:
    """One CLI invocation; no client-side retry; honest uncertain handling."""
    if runner_json is None:
        runner_json = run_json
    if runner is None:
        runner = run
    if expected_hash is None or not str(expected_hash).strip():
        raise PlanError("PLAN_HASH_MISMATCH",
                        "Create requires nonempty --plan-hash matching the reviewed plan.")
    payload, plan_hash = load_plan(plan_path, expected_hash, max_age_hours)
    if not approve:
        raise PlanError("NEED_APPROVAL", "Refusing without explicit --approve.")
    require_live_auth(auth)
    enforce_planned_context(payload, auth)
    validate_receipt_path(receipt_path)
    if _preverified_flight is not None:
        flight = _preverified_flight
    else:
        try:
            flight = preflight(payload, auth, hcloud_bin, timeout, runner_json,
                               allow_unavailable=allow_unavailable)
        except HCloudError as exc:
            receipt = _receipt(payload, plan_hash, "blocked", dry_run, None, None,
                               redact_text(str(exc)), None, auth, snipe_meta=_snipe_meta)
            _write_receipt_file(receipt, receipt_path)
            raise PreflightBlocked(f"Preflight probe failed: {exc}", []) from exc
    if not flight["passed"]:
        receipt = _receipt(payload, plan_hash, "blocked", dry_run, flight, None,
                           "Preflight failed; no write attempted.", None, auth,
                           snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        raise PreflightBlocked("Preflight failed; no write attempted.", flight["checks"])
    if dry_run:
        receipt = _receipt(payload, plan_hash, "dry_run", True, flight, None, None, None, auth,
                           snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        return receipt

    norm_type = _norm_numeric(str(payload["server_type"]).strip().lower())
    norm_loc = _norm_numeric(str(payload["location"]).strip().lower())
    norm_img = _norm_numeric(str(payload["image"]).strip().lower())
    argv: list[str] = ["server", "create", "--name", payload["name"],
                      "--type", norm_type, "--location", norm_loc,
                      "--image", norm_img]
    for key in payload.get("ssh_keys", []):
        argv += ["--ssh-key", _norm_numeric(str(key))]
    for k, v in (payload.get("labels") or {}).items():
        argv += ["--label", f"{k}={v}"]
    tmp_userdata: str | None = None
    if payload.get("user_data"):
        # Private snapshot of the reviewed bytes; re-verify digest at send time
        # so there is no TOCTOU between plan review and CLI load.
        send_bytes = str(payload["user_data"]).encode("utf-8")
        if PLAN_HASH_PREFIX + _sha_hex(send_bytes) != payload.get("user_data_sha256"):
            raise PlanError("PLAN_TAMPERED", "user-data bytes do not match reviewed digest.")
        handle = tempfile.NamedTemporaryFile(mode="wb", prefix="lh-userdata-", delete=False)
        try:
            try:
                os.chmod(handle.name, 0o600)
            except OSError:
                pass
            handle.write(send_bytes)
        finally:
            handle.close()
        tmp_userdata = handle.name
        argv += ["--user-data-from-file", tmp_userdata]
    argv += ["-o", "json"]
    try:
        # One CLI invocation: no loop, no client-side retry.
        stdout = runner(argv, auth, timeout=timeout, hcloud_bin=hcloud_bin)
    except HCloudError as exc:
        readback = _readback(payload["name"], auth, hcloud_bin, timeout, runner_json,
                             expected_name=payload["name"])
        detail = redact_text(str(exc) + (f" | {exc.stderr}" if exc.stderr else ""))
        if exc.code == "TIMEOUT":
            status = _uncertain_status(readback)
            receipt = _receipt(payload, plan_hash, status, False, flight, None,
                               f"Create timed out; see readback (no false success): {detail}",
                               readback, auth, snipe_meta=_snipe_meta)
            _write_receipt_file(receipt, receipt_path)
            raise UncertainError(status.upper(), receipt["error"], readback) from exc
        if readback.get("found") is True:
            receipt = _receipt(payload, plan_hash, "uncertain_exists", False, flight, None,
                               f"Create CLI failed but server exists; needs review: {detail}",
                               readback, auth, snipe_meta=_snipe_meta)
            _write_receipt_file(receipt, receipt_path)
            raise UncertainError("UNCERTAIN_EXISTS", receipt["error"], readback) from exc
        if readback.get("found") is None:
            receipt = _receipt(payload, plan_hash, "uncertain_unknown", False, flight, None,
                               f"Create failed and readback inconclusive: {detail}",
                               readback, auth, snipe_meta=_snipe_meta)
            _write_receipt_file(receipt, receipt_path)
            raise UncertainError("UNCERTAIN_UNKNOWN", receipt["error"], readback) from exc
        receipt = _receipt(payload, plan_hash, "failed", False, flight, None, detail, readback,
                           auth, snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        raise CreateError(exc.code, str(exc)) from exc
    finally:
        if tmp_userdata:
            try:
                os.unlink(tmp_userdata)
            except OSError:
                pass
    try:
        created = loads_json_bounded(stdout) if stdout.strip() else None
    except (json.JSONDecodeError, RecursionError):
        readback = _readback(payload["name"], auth, hcloud_bin, timeout, runner_json,
                             expected_name=payload["name"])
        status = _uncertain_status(readback)
        receipt = _receipt(payload, plan_hash, status, False, flight, None,
                           "Create returned invalid JSON; see readback (no false success).",
                           readback, auth, snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        raise UncertainError(status.upper(), receipt["error"], readback) from None
    server_obj = created.get("server") if isinstance(created, dict) else None
    server_id = server_obj.get("id") if isinstance(server_obj, dict) else None
    if server_id is None:
        readback = _readback(payload["name"], auth, hcloud_bin, timeout, runner_json,
                             expected_name=payload["name"])
        status = _uncertain_status(readback)
        receipt = _receipt(payload, plan_hash, status, False, flight, None,
                           "Create response lacked a server id; see readback (no false success).",
                           readback, auth, snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        raise UncertainError(status.upper(), receipt["error"], readback)
    readback = _readback(str(server_id), auth, hcloud_bin, timeout, runner_json,
                             expected_id=server_id, expected_name=payload["name"],
                             payload=payload)
    if readback.get("found") is not True:
        receipt = _receipt(payload, plan_hash, "uncertain_unknown", False, flight,
                           redact_obj(server_obj), "Readback did not confirm create (no false success).",
                           readback, auth, snipe_meta=_snipe_meta)
        _write_receipt_file(receipt, receipt_path)
        raise UncertainError("UNCERTAIN_UNKNOWN", receipt["error"], readback)
    receipt = _receipt(payload, plan_hash, "created", False, flight,
                       redact_obj(server_obj), None, readback, auth, snipe_meta=_snipe_meta)
    _write_receipt_file(receipt, receipt_path)
    return receipt

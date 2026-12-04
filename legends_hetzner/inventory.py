# SPDX-License-Identifier: MIT
"""Read-only inventory, image/snapshot/backup listing, and catalog views."""

from __future__ import annotations

from . import TOOL, __version__
from .hcloud import Auth, HCloudError, redact_obj, require_live_auth, run_json
from .servers import check_image_lifecycle

CATALOG_KINDS: dict[str, list[str]] = {
    "server-types": ["server-type", "list", "-o", "json"],
    "locations": ["location", "list", "-o", "json"],
    "images": ["image", "list", "-o", "json"],
    "ssh-keys": ["ssh-key", "list", "-o", "json"],
}

IMAGE_TYPES: tuple[str, ...] = ("all", "system", "app", "snapshot", "backup")
IMAGE_ARCHS: tuple[str, ...] = ("any", "x86", "arm")


def _as_list(data, what: str) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("servers", "server_types", "locations", "images", "ssh_keys", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return value
    raise HCloudError("HCLOUD_BAD_JSON", f"Unexpected {what} JSON shape: "
                      f"{type(data).__name__}; refusing false empty.")


def _image_is_deprecated(item: dict) -> bool:
    if "deprecation" in item:
        dep = item.get("deprecation")
        if isinstance(dep, dict):
            return bool(dep)
        if dep is not None:
            return True
        return bool(item.get("deprecated", False))
    if bool(item.get("deprecated", False)):
        return True
    for candidate in (item.get("name"), item.get("id")):
        if candidate is None:
            continue
        if check_image_lifecycle(str(candidate)) is not None:
            return True
    return False


def _summarize_images(items: list) -> dict:
    by_type: dict[str, int] = {}
    total_size_gb = 0.0
    deprecated_count = 0
    dict_items = [item for item in items if isinstance(item, dict)]
    for item in dict_items:
        img_type = str(item.get("type") or "unknown").strip().lower() or "unknown"
        by_type[img_type] = by_type.get(img_type, 0) + 1
        size = item.get("image_size")
        if isinstance(size, (int, float)) and not isinstance(size, bool):
            total_size_gb += float(size)
        if _image_is_deprecated(item):
            deprecated_count += 1
    return {
        "by_type": dict(sorted(by_type.items())),
        "total_image_size_gb": round(total_size_gb, 4),
        "deprecated_count": deprecated_count,
        "deprecation_field_present": all("deprecation" in item for item in dict_items),
    }


def inventory_servers(auth: Auth, hcloud_bin: str = "hcloud",
                      timeout: int | float | None = None) -> dict:
    require_live_auth(auth)
    data = run_json(["server", "list", "-o", "json"], auth,
                    timeout=timeout, hcloud_bin=hcloud_bin)
    servers = redact_obj(_as_list(data, "server list"))
    return {"servers": servers, "count": len(servers)}


def inventory_images(
    auth: Auth,
    *,
    image_type: str = "all",
    arch: str = "any",
    hcloud_bin: str = "hcloud",
    timeout: int | float | None = None,
    runner_json=None,
) -> dict:
    """List Hetzner images (all, system, app, snapshot, or backup) read-only."""
    want_type = (image_type or "all").strip().lower()
    if want_type not in IMAGE_TYPES:
        raise ValueError(
            f"unknown image type: {image_type!r}; choose from {', '.join(IMAGE_TYPES)}"
        )
    want_arch = (arch or "any").strip().lower()
    if want_arch not in IMAGE_ARCHS:
        raise ValueError(
            f"unknown architecture: {arch!r}; choose from {', '.join(IMAGE_ARCHS)}"
        )
    require_live_auth(auth)
    argv = ["image", "list"]
    if want_type != "all":
        argv += ["--type", want_type]
    if want_arch != "any":
        argv += ["--architecture", want_arch]
    argv += ["-o", "json"]
    fn_json = runner_json if runner_json is not None else run_json
    data = fn_json(argv, auth, timeout=timeout, hcloud_bin=hcloud_bin)
    items = redact_obj(_as_list(data, f"image ({want_type}) list"))
    return {
        "tool": TOOL,
        "version": __version__,
        "read_only": True,
        "type": want_type,
        "architecture": want_arch,
        "images": items,
        "count": len(items),
        "summary": _summarize_images(items),
    }


def inventory_snapshots(
    auth: Auth,
    *,
    arch: str = "any",
    hcloud_bin: str = "hcloud",
    timeout: int | float | None = None,
    runner_json=None,
) -> dict:
    """List Hetzner snapshots via read-only `hcloud image list --type snapshot`."""
    result = inventory_images(
        auth,
        image_type="snapshot",
        arch=arch,
        hcloud_bin=hcloud_bin,
        timeout=timeout,
        runner_json=runner_json,
    )
    return {
        "tool": result["tool"],
        "version": result["version"],
        "read_only": True,
        "type": "snapshot",
        "architecture": result["architecture"],
        "snapshots": result["images"],
        "count": result["count"],
        "summary": result["summary"],
    }


def inventory_backups(
    auth: Auth,
    *,
    arch: str = "any",
    hcloud_bin: str = "hcloud",
    timeout: int | float | None = None,
    runner_json=None,
) -> dict:
    """List Hetzner server backups via read-only `hcloud image list --type backup`."""
    result = inventory_images(
        auth,
        image_type="backup",
        arch=arch,
        hcloud_bin=hcloud_bin,
        timeout=timeout,
        runner_json=runner_json,
    )
    return {
        "tool": result["tool"],
        "version": result["version"],
        "read_only": True,
        "type": "backup",
        "architecture": result["architecture"],
        "backups": result["images"],
        "count": result["count"],
        "summary": result["summary"],
    }


def catalog(auth: Auth, kind: str = "all", hcloud_bin: str = "hcloud",
            timeout: int | float | None = None) -> dict:
    require_live_auth(auth)
    want = (kind or "all").strip().lower()
    if want == "all":
        out: dict = {}
        for name, argv in CATALOG_KINDS.items():
            key = name.replace("-", "_")
            items = redact_obj(_as_list(
                run_json(argv, auth, timeout=timeout, hcloud_bin=hcloud_bin), f"{name} list"))
            out[key] = {"items": items, "count": len(items)}
        return out
    if want not in CATALOG_KINDS:
        raise ValueError(f"unknown catalog kind: {kind}")
    items = redact_obj(_as_list(run_json(CATALOG_KINDS[want], auth,
                                         timeout=timeout, hcloud_bin=hcloud_bin), f"{want} list"))
    return {"kind": want, "items": items, "count": len(items)}

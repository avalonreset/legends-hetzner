# SPDX-License-Identifier: MIT
"""Subprocess argv adapter for the external `hcloud` CLI.

Stdlib only. No shell, bounded timeouts, sanitized errors, no token
printing or persistence. Child env strips endpoint/debug overrides so an
inherited HCLOUD_ENDPOINT/HCLOUD_DEBUG cannot divert the token or log it.
Single CLI invocation per call; upstream hcloud HTTP retries (if any) are
outside this wrapper (see scope limits).
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

_REAL_SUBPROCESS_RUN = subprocess.run
HETZNER_SERVER_TYPES_URL = "https://api.hetzner.cloud/v1/server_types"
HETZNER_IMAGES_URL = "https://api.hetzner.cloud/v1/images"
_ALLOWED_REST_IMAGE_TYPES = frozenset({"system", "app", "snapshot", "backup"})
_ALLOWED_REST_IMAGE_ARCHS = frozenset({"x86", "arm"})
_MAX_REST_BYTES = 2 * 1024 * 1024
_KNOWN_CONTEXT_TOKENS: set[str] = set()
_CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

DEFAULT_TIMEOUT = 30
MIN_TIMEOUT = 1
MAX_TIMEOUT = 120
ERROR_SNIPPET_MAX = 2000
MAX_JSON_DEPTH = 64
TOKEN_ENV = "HCLOUD_TOKEN"
_WINDOWS_SCRIPT_SHIM_EXTS = frozenset({
    ".bat",
    ".cmd",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".wsh",
    ".ps1",
})
_WINDOWS_BIN_EXTS = (".exe", ".com")
_JSON_DEPTH_TOKEN_RE = re.compile(r'"(?:[^"\\]++|\\[\s\S])*+"?|[{\[\]}]')
# Overrides stripped from the child env: custom endpoints could divert the
# token; debug/quiet/context overrides could log secrets, blank JSON output,
# or bypass single-source auth isolation. Upstream public defaults only.
STRIPPED_CHILD_ENV = (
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

# Redact only the known token value and credential-labeled values. Never a
# bare hex digest: plan_hash and user_data_sha256 must stay printable.
# Patterns use possessive quantifiers and Python key filtering to stay O(N).
_AUTHORIZATION_RE = re.compile(
    r'(?i)(Authorization\s*+:\s*+(?:[A-Za-z0-9._-]++\s++(?=[^\s"\',}\]]+))?)'
    r'(\[REDACTED\]|[^\s"\',}\]]++)'
)
_BEARER_RE = re.compile(r'(?i)(\bBearer\s++)(\[REDACTED\]|[^\s"\',}\]]++)')
_JSON_KEY_RE = re.compile(r"(?i)(?:token|secret|api[_-]?key|authorization)")
_KV_KEY_RE = re.compile(r"(?i)(?:token|api[_-]?key|secret)")
_JSON_DQ_PAIR_RE = re.compile(
    r'\\[\s\S]|("(?:[^"\\]++|\\[\s\S])*+"\s*+:\s*+")((?:[^"\\]++|\\[\s\S])*+)"'
)
_JSON_SQ_PAIR_RE = re.compile(
    r"\\[\s\S]|('(?:[^'\\]++|\\[\s\S])*+'\s*+:\s*+')((?:[^'\\]++|\\[\s\S])*+)'"
)
_KV_DQ_PAIR_RE = re.compile(
    r'(?<![\w.\-])([\w.\-]++)(\s*+[:=]\s*+")((?:[^"\\]++|\\[\s\S])*+)"'
)
_KV_SQ_PAIR_RE = re.compile(
    r"(?<![\w.\-])([\w.\-]++)(\s*+[:=]\s*+')((?:[^'\\]++|\\[\s\S])*+)'"
)
_KV_UNQ_RE = re.compile(
    r'(?<![\w.\-])([\w.\-]++)(\s*+[:=]\s*+["\']?+)(\[REDACTED\]|[^"\'\s,}\]]++)'
)
_SENSITIVE_KEY_RE = re.compile(r"(?i)(token|secret|api[_-]?key|bearer|authorization)")


class HCloudError(Exception):
    """Sanitized adapter failure (no secrets)."""

    def __init__(self, code: str, message: str, exit_code: int | None = None,
                 stderr: str | None = None):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.stderr = stderr


@dataclass(frozen=True)
class Auth:
    """Single explicit auth selection for one CLI invocation."""

    context: str | None
    token_present: bool
    source: str  # "context" | "token" | "none"


def _to_str(value) -> str:
    """Decode subprocess output defensively (bytes safe, never raises)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8", errors="replace")
        except (UnicodeDecodeError, ValueError):
            return repr(bytes(value))[:500]
    try:
        return str(value)
    except (UnicodeDecodeError, ValueError):
        return "<undecodable>"


def loads_json_bounded(text: str, *, max_depth: int = MAX_JSON_DEPTH, **kwargs):
    """Parse JSON after enforcing a deterministic linear-time nesting ceiling."""
    if not isinstance(text, str):
        raise TypeError(f"the JSON object must be str, not {type(text).__name__}")
    depth = 0
    for match in _JSON_DEPTH_TOKEN_RE.finditer(text):
        tok = match.group(0)
        if tok == "{" or tok == "[":
            depth += 1
            if depth > max_depth:
                raise RecursionError(
                    f"JSON nesting exceeds maximum depth of {max_depth}"
                )
        elif tok == "}" or tok == "]":
            if depth > 0:
                depth -= 1
    return json.loads(text, **kwargs)


def _redact_match(match: re.Match[str]) -> str:
    if match.group(2) == "[REDACTED]":
        return match.group(0)
    return f"{match.group(1)}[REDACTED]"


def _redact_json_dq(match: re.Match[str]) -> str:
    prefix = match.group(1)
    if prefix is None or not _JSON_KEY_RE.search(prefix):
        return match.group(0)
    return f'{prefix}[REDACTED]"'


def _redact_json_sq(match: re.Match[str]) -> str:
    prefix = match.group(1)
    if prefix is None or not _JSON_KEY_RE.search(prefix):
        return match.group(0)
    return f"{prefix}[REDACTED]'"


def _redact_kv_dq(match: re.Match[str]) -> str:
    key = match.group(1)
    if not _KV_KEY_RE.search(key):
        return match.group(0)
    return f'{key}{match.group(2)}[REDACTED]"'


def _redact_kv_sq(match: re.Match[str]) -> str:
    key = match.group(1)
    if not _KV_KEY_RE.search(key):
        return match.group(0)
    return f"{key}{match.group(2)}[REDACTED]'"


def _redact_kv_unq(match: re.Match[str]) -> str:
    key = match.group(1)
    if not _KV_KEY_RE.search(key) or match.group(3) == "[REDACTED]":
        return match.group(0)
    return f"{key}{match.group(2)}[REDACTED]"


def redact_text(text: str) -> str:
    """Redact the known token and credential-labeled values only."""
    if not text:
        return "" if text is None else text
    out = _to_str(text)
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if token:
        out = out.replace(token, "[REDACTED]")
    for ctx_token in tuple(_KNOWN_CONTEXT_TOKENS):
        cleaned_ctx = (ctx_token or "").strip() if isinstance(ctx_token, str) else ""
        if cleaned_ctx:
            out = out.replace(cleaned_ctx, "[REDACTED]")
    out = _AUTHORIZATION_RE.sub(_redact_match, out)
    out = _BEARER_RE.sub(_redact_match, out)
    out = _JSON_DQ_PAIR_RE.sub(_redact_json_dq, out)
    out = _JSON_SQ_PAIR_RE.sub(_redact_json_sq, out)
    out = _KV_DQ_PAIR_RE.sub(_redact_kv_dq, out)
    out = _KV_SQ_PAIR_RE.sub(_redact_kv_sq, out)
    return _KV_UNQ_RE.sub(_redact_kv_unq, out)


def _redact_iterative(obj, *, redact_all: bool):
    """Iteratively redact nested dicts/lists without Python recursion limits."""
    if isinstance(obj, str):
        return "[REDACTED]" if redact_all else redact_text(obj)
    if not isinstance(obj, (list, dict)):
        return obj

    root = [] if isinstance(obj, list) else {}
    stack: list[tuple[object, object, bool]] = [(obj, root, redact_all)]
    while stack:
        src, dst, force_all = stack.pop()
        if isinstance(src, list):
            dst.extend([None] * len(src))
            for idx, val in enumerate(src):
                if isinstance(val, str):
                    dst[idx] = "[REDACTED]" if force_all else redact_text(val)
                elif isinstance(val, list):
                    child_list: list = []
                    dst[idx] = child_list
                    stack.append((val, child_list, force_all))
                elif isinstance(val, dict):
                    child_dict: dict = {}
                    dst[idx] = child_dict
                    stack.append((val, child_dict, force_all))
                else:
                    dst[idx] = val
        else:
            for key, val in src.items():
                child_all = force_all or (
                    isinstance(key, str) and bool(_SENSITIVE_KEY_RE.search(key))
                )
                if isinstance(val, str):
                    dst[key] = "[REDACTED]" if child_all else redact_text(val)
                elif isinstance(val, list):
                    child_list = []
                    dst[key] = child_list
                    stack.append((val, child_list, child_all))
                elif isinstance(val, dict):
                    child_dict = {}
                    dst[key] = child_dict
                    stack.append((val, child_dict, child_all))
                else:
                    dst[key] = val
    return root


def _redact_all(obj):
    return _redact_iterative(obj, redact_all=True)


def redact_obj(obj):
    """Iteratively redact nested dicts/lists; sensitive-keyed values fully redacted."""
    return _redact_iterative(obj, redact_all=False)


def _truncate(text: str, limit: int = ERROR_SNIPPET_MAX) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"...<truncated {len(text) - limit} chars>"


def resolve_auth(context: str | None) -> Auth:
    """Resolve explicit auth: HCLOUD_TOKEN xor --context."""
    ctx = (context or "").strip() or None
    if ctx is not None and not _CONTEXT_RE.match(ctx):
        raise HCloudError(
            "AUTH_INVALID_CONTEXT",
            "Invalid --context name; use 1..64 alphanumeric/._- chars without leading '-'.",
        )
    token_present = bool((os.environ.get(TOKEN_ENV) or "").strip())
    if ctx and token_present:
        raise HCloudError(
            "AUTH_AMBIGUOUS",
            f"Set exactly one auth method: unset {TOKEN_ENV} or omit --context.",
        )
    if ctx:
        return Auth(context=ctx, token_present=False, source="context")
    if token_present:
        return Auth(context=None, token_present=True, source="token")
    return Auth(context=None, token_present=False, source="none")


def require_live_auth(auth: Auth) -> None:
    if auth.source == "none":
        raise HCloudError(
            "AUTH_MISSING",
            f"Live command needs explicit auth: set {TOKEN_ENV} or pass --context NAME.",
        )


def clamp_timeout(timeout: int | float | None) -> int:
    try:
        value = int(timeout if timeout is not None else DEFAULT_TIMEOUT)
    except (TypeError, ValueError, OverflowError):
        value = DEFAULT_TIMEOUT
    return max(MIN_TIMEOUT, min(MAX_TIMEOUT, value))


def build_argv(base_args: list[str], auth: Auth, hcloud_bin: str = "hcloud") -> list[str]:
    """Build argv list; refuses token values in args (fail closed)."""
    binary = (hcloud_bin or "").strip() or "hcloud"
    argv: list[str] = [binary]
    if auth.context:
        if not _CONTEXT_RE.match(auth.context):
            raise HCloudError(
                "AUTH_INVALID_CONTEXT",
                "Invalid --context name; use 1..64 alphanumeric/._- chars without leading '-'.",
            )
        argv += ["--context", auth.context]
    argv += list(base_args)
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if token:
        for part in argv[1:]:
            if token == part or (len(token) >= 8 and token in part):
                raise HCloudError(
                    "AUTH_LEAK_REFUSED",
                    "Refusing argv containing the API token value.",
                )
    return argv


def _is_windows_script_shim(path_str: str) -> bool:
    ext = os.path.splitext(path_str.rstrip(". "))[1].lower()
    return ext in _WINDOWS_SCRIPT_SHIM_EXTS


def _norm_win_path(path_str: str) -> str:
    return os.path.normcase(os.path.normpath(path_str))


def _is_within_dir(path_norm: str, dir_norm: str) -> bool:
    try:
        return os.path.commonpath([path_norm, dir_norm]) == dir_norm
    except ValueError:
        return False


def _is_win_reparse_link(path_str: str) -> bool:
    """Return True if path_str is a symlink or Windows name-surrogate reparse link."""
    try:
        st = os.lstat(path_str)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    tag = getattr(st, "st_reparse_tag", 0)
    if tag != 0:
        return bool(tag & 0x20000000)
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & 0x0400)


def _is_non_link_descendant(path_abs: str, cwd_abs: str, cwd_real: str) -> bool:
    """Return True iff path_abs is a genuine descendant of CWD without link redirection.

    Walks top-down from the drive root across proper ancestors of path_abs so
    Windows 8.3 short-path aliases (e.g., RUNNER~1 vs runneradmin) match
    cwd_real while nested junction redirects (e.g., evil_outer/sub -> work_cwd/sub)
    are stopped at the redirecting junction.
    """
    parts = Path(path_abs).parts
    if len(parts) < 2:
        return False
    cur = Path(parts[0])
    cur_str = str(cur)
    if _norm_win_path(cur_str) == cwd_abs:
        return True
    try:
        if _norm_win_path(os.path.realpath(cur_str)) == cwd_real:
            return True
    except OSError:
        return False
    for part in parts[1:-1]:
        cur = cur / part
        cur_str = str(cur)
        if _norm_win_path(cur_str) == cwd_abs:
            return True
        try:
            cur_real = _norm_win_path(os.path.realpath(cur_str))
        except OSError:
            return False
        if _is_win_reparse_link(cur_str):
            if _is_within_dir(cur_real, cwd_real):
                return False
            continue
        if cur_real == cwd_real:
            return True
    return False


def _is_abs_path_dir(entry: str) -> bool:
    if not entry:
        return False
    if sys.platform == "win32":
        drive, _ = os.path.splitdrive(entry)
        return bool(drive) and os.path.isabs(entry)
    return os.path.isabs(entry)


def resolve_hcloud_executable(hcloud_bin: str = "hcloud") -> str | None:
    """Resolve `hcloud` safely without CWD or Windows script-shim hijacks.

    Explicit paths reject NUL bytes, Windows drive-relative paths, and Windows
    script shims. Bare names search only absolute `PATH` directories (never
    empty, relative, or Windows CWD entries or links redirecting into CWD) and
    on Windows match only binary extensions (.exe/.com). Legitimate package
    manager symlinks/junctions on `PATH` (Homebrew, usr-merge, Nix, WinGet
    Links, Scoop shims/current, WindowsApps AppExecLink stubs) are preserved.
    """
    if hcloud_bin is None:
        raw = ""
    elif not isinstance(hcloud_bin, str) or "\x00" in hcloud_bin:
        return None
    else:
        raw = hcloud_bin
    binary = raw.strip() or "hcloud"
    if "\x00" in binary:
        return None
    if sys.platform == "win32" and binary.endswith("."):
        return None

    drive, _ = os.path.splitdrive(binary)
    has_sep = (os.sep in binary) or bool(os.altsep and os.altsep in binary) or bool(drive)
    if has_sep:
        if drive and not os.path.isabs(binary):
            return None
        if _is_windows_script_shim(binary):
            return None
        try:
            if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
                return None
            resolved_real = os.path.realpath(binary)
        except OSError:
            return None
        if _is_windows_script_shim(resolved_real):
            return None
        return os.path.abspath(binary)

    if binary in (".", "..") or _is_windows_script_shim(binary):
        return None

    if sys.platform == "win32":
        ext = os.path.splitext(binary.rstrip(". "))[1].lower()
        if ext in _WINDOWS_BIN_EXTS:
            candidate_names: tuple[str, ...] = (binary,)
        else:
            candidate_names = tuple(f"{binary}{suffix}" for suffix in _WINDOWS_BIN_EXTS)
        try:
            cwd_str = os.getcwd()
            cwd_abs: str | None = _norm_win_path(os.path.abspath(cwd_str))
            cwd_real: str | None = _norm_win_path(os.path.realpath(cwd_str))
        except OSError:
            cwd_abs = None
            cwd_real = None
    else:
        candidate_names = (binary,)
        cwd_abs = None
        cwd_real = None

    raw_path = os.environ.get("PATH") or ""
    for raw_entry in raw_path.split(os.pathsep):
        entry = raw_entry.strip().strip('"') if sys.platform == "win32" else raw_entry
        if not entry or "\x00" in entry or not _is_abs_path_dir(entry):
            continue
        if sys.platform == "win32" and cwd_real is not None and cwd_abs is not None:
            try:
                entry_abs = os.path.abspath(entry)
                entry_real = _norm_win_path(os.path.realpath(entry))
            except OSError:
                continue
            if entry_real == cwd_real:
                continue
            if _is_within_dir(entry_real, cwd_real) and not _is_non_link_descendant(entry_abs, cwd_abs, cwd_real):
                continue
        for name in candidate_names:
            candidate = os.path.join(entry, name)
            if _is_windows_script_shim(candidate):
                continue
            try:
                if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
                    continue
                cand_real_path = os.path.realpath(candidate)
            except OSError:
                continue
            if _is_windows_script_shim(cand_real_path):
                continue
            if sys.platform == "win32" and cwd_real is not None and cwd_abs is not None:
                cand_abs = os.path.abspath(candidate)
                cand_real = _norm_win_path(cand_real_path)
                if os.path.dirname(cand_real) == cwd_real:
                    continue
                if _is_within_dir(cand_real, cwd_real) and not _is_non_link_descendant(cand_abs, cwd_abs, cwd_real):
                    continue
            return os.path.abspath(candidate)
    return None


def which_hcloud(hcloud_bin: str = "hcloud") -> str | None:
    return resolve_hcloud_executable(hcloud_bin)


def _child_env(auth: Auth) -> dict[str, str]:
    env = dict(os.environ)
    # Enforce single-source auth isolation: only pass HCLOUD_TOKEN in token
    # mode, and only allow HCLOUD_CONFIG in named --context mode.
    if auth.source == "token":
        token = (os.environ.get(TOKEN_ENV) or "").strip()
        if token:
            env[TOKEN_ENV] = token
        else:
            env.pop(TOKEN_ENV, None)
    else:
        env.pop(TOKEN_ENV, None)
    if auth.source != "context":
        env.pop("HCLOUD_CONFIG", None)
    for key in STRIPPED_CHILD_ENV:
        env.pop(key, None)
    return env


def run(base_args: list[str], auth: Auth, timeout: int | float | None = None,
        hcloud_bin: str = "hcloud") -> str:
    """Run one hcloud CLI invocation; no client-side retry. Returns stdout."""
    bounded = clamp_timeout(timeout)
    argv = build_argv(base_args, auth, hcloud_bin)
    label = (base_args[0] if base_args else "call").strip() or "call"
    if subprocess.run is _REAL_SUBPROCESS_RUN:
        resolved = resolve_hcloud_executable(argv[0])
        if resolved is None:
            safe_bin = redact_text(argv[0]).replace("\x00", "")
            raise HCloudError(
                "HCLOUD_NOT_FOUND",
                f"hcloud executable not found: {safe_bin}.",
            )
        argv[0] = resolved
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=bounded,
            env=_child_env(auth),
        )
    except FileNotFoundError:
        raise HCloudError(
            "HCLOUD_NOT_FOUND",
            f"hcloud executable not found: {(hcloud_bin or 'hcloud').strip() or 'hcloud'}.",
        ) from None
    except subprocess.TimeoutExpired as exc:
        # Output may be bytes even with text=True; TimeoutExpired carries
        # output/stderr (older) and stdout/stderr (newer); decode defensively.
        err_raw = getattr(exc, "stderr", None)
        out_raw = getattr(exc, "stdout", None)
        if out_raw is None:
            out_raw = getattr(exc, "output", None)
        partial = _truncate(redact_text((_to_str(err_raw) + _to_str(out_raw)).strip()))
        raise HCloudError(
            "TIMEOUT",
            f"hcloud call timed out after {bounded}s: {label}.",
            stderr=partial or None,
        ) from None
    except (PermissionError, OSError) as exc:
        detail = _truncate(redact_text(_to_str(exc)))
        raise HCloudError(
            "HCLOUD_OS_ERROR",
            f"hcloud launch failed ({type(exc).__name__}): {label}.",
            stderr=detail or None,
        ) from None
    except UnicodeDecodeError as exc:
        detail = _truncate(redact_text(_to_str(exc)))
        raise HCloudError(
            "HCLOUD_DECODE_ERROR",
            f"hcloud output undecodable: {label}.",
            stderr=detail or None,
        ) from None
    stderr_s = _to_str(proc.stderr)
    stdout_s = _to_str(proc.stdout)
    if proc.returncode != 0:
        snippet = _truncate(redact_text((stderr_s or stdout_s).strip()))
        raise HCloudError(
            "HCLOUD_EXIT",
            f"hcloud exited {proc.returncode}: {label} failed.",
            exit_code=proc.returncode,
            stderr=snippet or None,
        )
    return stdout_s


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject all HTTP redirects fail-closed so Bearer credentials never redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirects are refused ({code})",
            headers,
            fp,
        )


def _default_rest_opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )


def _resolve_rest_token(auth: Auth) -> str | None:
    """Resolve the active token for read-only REST catalog enrichment.

    Never reads third-party CLI credential stores (%APPDATA%/hcloud/cli.toml
    or ~/.config/hcloud/cli.toml) in Python per Windows 11 EDR Gate Law 3.
    Only uses HCLOUD_TOKEN from os.environ when auth.source == 'token'.
    """
    if auth.source == "token":
        tok = (os.environ.get(TOKEN_ENV) or "").strip()
        return tok or None
    return None


def _server_types_need_enrichment(items: list) -> bool:
    """Return True when hcloud (such as 1.61.0) omitted category or available."""
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict):
            continue
        if not item.get("category"):
            return True
        locs = item.get("locations")
        if isinstance(locs, list):
            for loc in locs:
                if isinstance(loc, dict) and "available" not in loc:
                    return True
    return False


def enrich_server_types_via_rest(
    items: list,
    auth: Auth,
    timeout: int | float | None = None,
    opener=None,
) -> tuple[list, bool]:
    """Enrich server-type list with category/available from official REST API.

    Used when an older hcloud binary (such as 1.61.0) strips locations[].available
    and category from `hcloud server-type list -o json`. Read-only, stdlib only,
    official endpoint only. Fails open to the original CLI list if unreachable.
    """
    if not _server_types_need_enrichment(items):
        return items, False
    token = _resolve_rest_token(auth)
    if not token:
        return items, False
    bounded = clamp_timeout(timeout)
    if opener is not None:
        open_fn = opener
    else:
        open_fn = _default_rest_opener().open
    rest_by_name: dict[str, dict] = {}
    rest_by_id: dict[int, dict] = {}
    page = 1
    try:
        while page <= 5:
            url = f"{HETZNER_SERVER_TYPES_URL}?per_page=50&page={page}"
            if not url.startswith("https://api.hetzner.cloud/v1/server_types"):
                raise ValueError("Refusing non-official Hetzner REST endpoint")
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "User-Agent": f"legends-hetzner/{__version__}",
                },
                method="GET",
            )
            with open_fn(req, timeout=bounded) as resp:
                raw = resp.read(_MAX_REST_BYTES + 1)
            if len(raw) > _MAX_REST_BYTES:
                raise ValueError("REST response exceeds _MAX_REST_BYTES limit")
            payload = loads_json_bounded(_to_str(raw))
            if not isinstance(payload, dict):
                break
            st_list = payload.get("server_types")
            if not isinstance(st_list, list):
                break
            for st in st_list:
                if not isinstance(st, dict):
                    continue
                name = str(st.get("name") or "").strip().lower()
                if name:
                    rest_by_name[name] = st
                st_id = st.get("id")
                if isinstance(st_id, int) and not isinstance(st_id, bool):
                    rest_by_id[st_id] = st
            meta = payload.get("meta")
            pagination = meta.get("pagination") if isinstance(meta, dict) else None
            next_page = pagination.get("next_page") if isinstance(pagination, dict) else None
            if not isinstance(next_page, int) or isinstance(next_page, bool) or next_page <= page:
                break
            page = next_page
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        json.JSONDecodeError,
        RecursionError,
    ):
        return items, False

    if not rest_by_name and not rest_by_id:
        return items, False

    enriched_any = False
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        item_name = str(item.get("name") or "").strip().lower()
        rest_st = (
            rest_by_id.get(item_id)
            if isinstance(item_id, int) and not isinstance(item_id, bool)
            else None
        ) or rest_by_name.get(item_name)
        if not isinstance(rest_st, dict):
            continue
        if not item.get("category") and rest_st.get("category"):
            item["category"] = rest_st["category"]
            enriched_any = True
        if not item.get("prices") and isinstance(rest_st.get("prices"), list):
            item["prices"] = rest_st["prices"]
            enriched_any = True
        rest_locs = rest_st.get("locations")
        if not isinstance(rest_locs, list):
            continue
        rest_loc_by_name = {
            str(rl.get("name") or "").strip().lower(): rl
            for rl in rest_locs
            if isinstance(rl, dict) and rl.get("name")
        }
        rest_loc_by_id = {
            rl["id"]: rl
            for rl in rest_locs
            if isinstance(rl, dict)
            and isinstance(rl.get("id"), int)
            and not isinstance(rl.get("id"), bool)
        }
        locs = item.get("locations")
        if isinstance(locs, list):
            for loc in locs:
                if not isinstance(loc, dict):
                    continue
                loc_id = loc.get("id")
                loc_name = str(loc.get("name") or "").strip().lower()
                rl = (
                    rest_loc_by_id.get(loc_id)
                    if isinstance(loc_id, int) and not isinstance(loc_id, bool)
                    else None
                ) or rest_loc_by_name.get(loc_name)
                if not isinstance(rl, dict):
                    continue
                if "available" not in loc and "available" in rl:
                    loc["available"] = rl["available"]
                    enriched_any = True
                if "recommended" not in loc and "recommended" in rl:
                    loc["recommended"] = rl["recommended"]
                    enriched_any = True
    return items, enriched_any


def _images_need_enrichment(items: list) -> bool:
    """Return True when hcloud (such as 1.61.0) omitted image.deprecation."""
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if isinstance(item, dict) and "deprecation" not in item:
            return True
    return False


def _extract_image_list_filters(base_args: list[str]) -> tuple[str | None, str | None]:
    """Extract single --type and --architecture filters from `image list` args."""
    types_found: list[str] = []
    archs_found: list[str] = []
    args = list(base_args)
    idx = 2
    while idx < len(args):
        part = str(args[idx])
        if part in ("--type", "-t") and idx + 1 < len(args):
            types_found.append(str(args[idx + 1]).strip().lower())
            idx += 2
            continue
        if part.startswith("--type="):
            types_found.append(part.split("=", 1)[1].strip().lower())
            idx += 1
            continue
        if part in ("--architecture", "-a") and idx + 1 < len(args):
            archs_found.append(str(args[idx + 1]).strip().lower())
            idx += 2
            continue
        if part.startswith("--architecture="):
            archs_found.append(part.split("=", 1)[1].strip().lower())
            idx += 1
            continue
        idx += 1
    img_type = (
        types_found[0]
        if len(types_found) == 1 and types_found[0] in _ALLOWED_REST_IMAGE_TYPES
        else None
    )
    img_arch = (
        archs_found[0]
        if len(archs_found) == 1 and archs_found[0] in _ALLOWED_REST_IMAGE_ARCHS
        else None
    )
    return img_type, img_arch


def enrich_images_via_rest(
    items: list,
    auth: Auth,
    timeout: int | float | None = None,
    opener=None,
    image_type: str | None = None,
    architecture: str | None = None,
) -> tuple[list, bool]:
    """Enrich image list with post-2026-11-02 `deprecation` objects from REST API.

    Used when an older hcloud binary (such as 1.61.0) strips image.deprecation
    and emits legacy `"deprecated": null` from `hcloud image list -o json`.
    Read-only, stdlib only, official endpoint only, token mode only (never reads
    third-party CLI credential stores in `--context` mode). Fails open to the
    original CLI list if unreachable.
    """
    if not _images_need_enrichment(items):
        return items, False
    token = _resolve_rest_token(auth)
    if not token:
        return items, False
    bounded = clamp_timeout(timeout)
    if opener is not None:
        open_fn = opener
    else:
        open_fn = _default_rest_opener().open
    want_type = (image_type or "").strip().lower() if isinstance(image_type, str) else ""
    if want_type not in _ALLOWED_REST_IMAGE_TYPES:
        want_type = ""
    want_arch = (architecture or "").strip().lower() if isinstance(architecture, str) else ""
    if want_arch not in _ALLOWED_REST_IMAGE_ARCHS:
        want_arch = ""

    rest_by_id: dict[int, dict] = {}
    page = 1
    try:
        while page <= 20:
            params: list[tuple[str, str]] = [("include_deprecated", "true")]
            if want_type:
                params.append(("type", want_type))
            if want_arch:
                params.append(("architecture", want_arch))
            params.append(("per_page", "50"))
            params.append(("page", str(page)))
            url = f"{HETZNER_IMAGES_URL}?{urllib.parse.urlencode(params)}"
            if not url.startswith("https://api.hetzner.cloud/v1/images?"):
                raise ValueError("Refusing non-official Hetzner REST endpoint")
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "User-Agent": f"legends-hetzner/{__version__}",
                },
                method="GET",
            )
            with open_fn(req, timeout=bounded) as resp:
                raw = resp.read(_MAX_REST_BYTES + 1)
            if len(raw) > _MAX_REST_BYTES:
                raise ValueError("REST response exceeds _MAX_REST_BYTES limit")
            payload = loads_json_bounded(_to_str(raw))
            if not isinstance(payload, dict):
                break
            img_list = payload.get("images")
            if not isinstance(img_list, list):
                break
            for img in img_list:
                if not isinstance(img, dict):
                    continue
                img_id = img.get("id")
                if isinstance(img_id, int) and not isinstance(img_id, bool):
                    rest_by_id[img_id] = img
            meta = payload.get("meta")
            pagination = meta.get("pagination") if isinstance(meta, dict) else None
            next_page = pagination.get("next_page") if isinstance(pagination, dict) else None
            if not isinstance(next_page, int) or isinstance(next_page, bool) or next_page <= page:
                break
            page = next_page
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        json.JSONDecodeError,
        RecursionError,
    ):
        return items, False

    if not rest_by_id:
        return items, False

    enriched_any = False
    for item in items:
        if not isinstance(item, dict) or "deprecation" in item:
            continue
        item_id = item.get("id")
        rest_img = (
            rest_by_id.get(item_id)
            if isinstance(item_id, int) and not isinstance(item_id, bool)
            else None
        )
        if not isinstance(rest_img, dict):
            continue
        if "deprecation" in rest_img:
            item["deprecation"] = rest_img["deprecation"]
            enriched_any = True
    return items, enriched_any


def run_json(base_args: list[str], auth: Auth, timeout: int | float | None = None,
             hcloud_bin: str = "hcloud"):
    """Run one hcloud call and parse stdout as JSON."""
    out = run(base_args, auth, timeout=timeout, hcloud_bin=hcloud_bin)
    try:
        parsed = loads_json_bounded(out) if out.strip() else None
    except (json.JSONDecodeError, RecursionError) as exc:
        snippet = _truncate(redact_text(out.strip()))
        reason = exc.msg if isinstance(exc, json.JSONDecodeError) else "maximum nesting depth exceeded"
        raise HCloudError(
            "HCLOUD_BAD_JSON",
            f"hcloud returned invalid JSON: {reason}.",
            stderr=snippet or None,
        ) from None
    if (
        isinstance(parsed, list)
        and list(base_args)[:2] == ["server-type", "list"]
        and subprocess.run is _REAL_SUBPROCESS_RUN
    ):
        parsed, _ = enrich_server_types_via_rest(parsed, auth, timeout=timeout)
    elif (
        isinstance(parsed, list)
        and list(base_args)[:2] == ["image", "list"]
        and subprocess.run is _REAL_SUBPROCESS_RUN
    ):
        img_type, img_arch = _extract_image_list_filters(base_args)
        parsed, _ = enrich_images_via_rest(
            parsed,
            auth,
            timeout=timeout,
            image_type=img_type,
            architecture=img_arch,
        )
    return parsed

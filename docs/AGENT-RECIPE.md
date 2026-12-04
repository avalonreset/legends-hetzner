# `legends-hetzner` agent recipe (canonical)

Module `legends-hetzner`. Agent-operated Hetzner Cloud workflows that wrap
the official `hcloud` CLI with reviewed plans, read-only preflight, read-only
image/snapshot/backup inventory, Cost-Optimized stock radar and rate-limit-safe
sniping, and a source-cited reference library.

The only registered skill is `cto-legends`. This file is the canonical task
instruction for the module. No standalone module skill exists or is required.
No MCP server is required; see `docs/LIMITATIONS.md` for the MCP finding.

Read first, in order:

1. `docs/CLI-CONTRACT.json` and `routes.json` (exact CLI syntax and route catalog, source of truth)
2. `docs/CTO-SIZING-AND-SNIPING.md` (Fractional CTO hardware selection, x86 vs ARM64, tier ladder, rescale rules, and rate-limit-safe sniping)
3. `docs/LIMITATIONS.md` (honest scope boundaries and untested items)
4. `docs/SOURCES.md` (source ledger with observation dates and URLs)
5. The runbook for the task at hand (list below)

## Runtime shape

- Entries: `python -m legends_hetzner` and the `legends-hetzner` console script.
- Python 3.11+ standard library only. No third-party runtime dependency.
- Provider calls go to the external `hcloud` executable via argv with
  `shell=False` and a bounded timeout. `hcloud` is an upstream prerequisite,
  never vendored. Recommended `hcloud` baseline is `v1.72.0+` (latest
  verified `v1.72.1`; security floor `v1.70.2` for Go `CVE-2026-111943`).
- Live `server create` has a validated disposable canary from a Windows
  client to an Ubuntu 24.04 server, including readback, SSH, cloud-init and
  cleanup. This does not prove every OS/image/location combination or
  application health. See `docs/VALIDATION.md` and `docs/LIVE-CANARY.md`.

## Authentication rule (contract v4)

Exactly one auth source per invocation:

- `HCLOUD_TOKEN` environment variable, or
- `--context NAME` selecting an `hcloud` named context.

Both set is `AUTH_AMBIGUOUS` (exit 2). Neither set on a live command is
`AUTH_MISSING` (exit 5). With `--context`, the flag is passed to every
`hcloud` call and `HCLOUD_TOKEN` is removed from the child environment.
`server plan` records the active `--context` as `planned_context` (or null
in token mode); `server preflight` and `server create` enforce it and fail
with `PLAN_CONTEXT_MISMATCH` (exit 2) when the active selection differs.
Tokens never appear in argv, output, receipts, or plan files. See `docs/AUTH.md`.

Global flags: `--context NAME`, `--timeout SECS` (default 30, range 1-120),
`--hcloud-bin PATH` (default `hcloud`), `--version`.

## Commands (contract v4)

| Command | Auth | Cost | Purpose |
|---|---|---|---|
| `doctor` | offline | `$0` | No auth. Reads `hcloud` version and checks security floor (`v1.70.2`, `CVE-2026-111943`) and recommended baseline (`v1.72.0+`, latest verified `v1.72.1`) as non-fatal warnings. Exit nonzero only when `hcloud` is missing, errored, or Python < 3.11. JSON to stdout. |
| `doctor --live` | live read-only | `$0` | Read-only probe via location list on top of offline checks. JSON to stdout. |
| `inventory` | live read-only | `$0` | `{"servers": [...], "count": n}` JSON to stdout. |
| `catalog [--kind all\|server-types\|locations\|images\|ssh-keys]` | live read-only | `$0` | Live catalog snapshot. JSON to stdout. |
| `images [--type all\|system\|app\|snapshot\|backup] [--arch any\|x86\|arm]` | live read-only | `$0` | Read-only image inventory filtered by type and architecture with storage size and deprecation summaries. Zero mutations. |
| `snapshots [--arch any\|x86\|arm]` | live read-only | `$0` | Read-only snapshot inventory (`hcloud image list --type snapshot -o json`) with storage footprint and deprecation counts. Zero mutations. |
| `backups [--arch any\|x86\|arm]` | live read-only | `$0` | Read-only automatic server backup inventory (`hcloud image list --type backup -o json`) with size summary. Zero mutations. |
| `radar [--category cost_optimized\|regular_purpose\|general_purpose\|all] [--locations LOCS] [--germany-only] [--arch any\|x86\|arm] [--types TYPES] [--watch] [--interval SECS] [--jitter SECS] [--max-polls N]` | live read-only | `$0` | Sweeps live server-type stock, prices, and Fractional CTO tier recommendations (default `cost_optimized` in `fsn1,nbg1,hel1`). With `--watch`, polls at safe jittered intervals (`>= 30`s) and exits 0 when stock opens or 3 when no match opens. |
| `server plan --name NAME --type TYPE --location LOC --image IMG --ssh-key KEY [--ssh-key KEY...] [--user-data FILE] [--label k=v ...] --out FILE` | offline | `$0` | Writes an immutable plan file `{plan: {...}, plan_hash: sha256:...}`. SSH key required (names or numeric IDs). Guards retired `debian-11` (`IMAGE_UNAVAILABLE`, exit 2) and warns on deprecated `fedora-43`. Records `planned_context` and snapshots reviewed user-data bytes with digest. Refuses to overwrite `--out`. User data at most 32768 bytes and must start with `#cloud-config` or `#!/`. Plans may contain plaintext bootstrap config: keep private, no secrets. |
| `server preflight --plan FILE [--max-plan-age-hours H] [--allow-unavailable]` | live read-only | `$0` | Verifies plan hash, planned context, digest, and age, then checks name, type, location, image (including retired `debian-11` guard and `deprecation` object), and keys. No writes. |
| `server create --plan FILE --plan-hash sha256:... --approve [--dry-run] [--receipt FILE] [--max-plan-age-hours H] [--allow-unavailable]` | live | billable unless `--dry-run` | Requires `--approve` plus a matching `--plan-hash`. Single CLI invocation; the wrapper never retries (upstream `hcloud` may perform internal retries). Uncertain results are reported honestly with nonzero exit. Receipts are redacted. `--dry-run` runs preflight only. |
| `server snipe --plan FILE --plan-hash sha256:... --approve [--dry-run] [--receipt FILE] [--max-plan-age-hours H] [--allow-unavailable] [--interval SECS] [--jitter SECS] [--max-polls N]` | live | billable unless `--dry-run` | Rate-limit-safe sniper (`--interval >= 30`s, bounded `--max-polls 1..120`). Aborts immediately on poll 1 if any non-capacity preflight check fails; polls read-only while `location_available` is `false`; executes at most one `server create` invocation the moment confirmed `available=true` capacity opens. |
| `resources` | offline | `$0` | Resolves recipe, `routes.json`, pack, cloud-init, and skill paths. JSON with absolute paths. |

Exit codes: 0 success (including passing dry-run; `doctor` when offline checks
pass even if `hcloud` upgrade warnings are present), 1 provider or adapter
failure, sanitized (also offline `doctor` with missing or errored `hcloud`),
2 usage, validation, plan, retired-image guard, or auth-ambiguous (includes
`PLAN_TAMPERED`, `PLAN_STALE`, `PLAN_HASH_MISMATCH`, `PLAN_CONTEXT_MISMATCH`,
`IMAGE_UNAVAILABLE`, `NEED_APPROVAL`, `AUTH_AMBIGUOUS`), 3 preflight blocked
with no write attempted, 4 create failed or uncertain, 5 auth missing for a
live command.

If `docs/CLI-CONTRACT.json` or `routes.json` in the checkout differs from
this summary, the machine-readable contract wins. Never invent wrapper flags.

## Standard flows

1. Onboard: `docs/ONBOARDING.md`. Install `hcloud` (`v1.72.0+` recommended,
   minimum `v1.70.2` for `CVE-2026-111943`), run offline `doctor`, create a
   named context, run live `doctor --live` and a first `catalog` probe.
2. Read-only survey: `inventory`, `catalog --kind ...`, `images`, `snapshots`,
   `backups`. Record OS, `hcloud` version, wrapper version, context name
   (never the token), exit codes.
3. Planned server: `server plan`, then `server preflight`, then
   `server create --dry-run`, all under the same auth selection (the
   planned context is enforced). A live create additionally needs explicit owner
   authorization for a defined disposable or production scope, and the receipt
   status must be reported exactly (`created`, `failed`, or `uncertain_*`).
   Never retry a create blindly; an uncertain result needs inspection first.
4. SSH and bootstrap: `docs/SSH-BOOTSTRAP.md`. Keys are selected at creation
   and cannot be injected into existing servers by Hetzner. Verify access and
   cloud-init completion before declaring success.
5. Backups and restore: `docs/BACKUPS.md`. Use `legends-hetzner snapshots`,
   `legends-hetzner backups`, or `legends-hetzner images --type snapshot|backup`
   for safe read-only inventory. Mutating backup/snapshot creation, deletion,
   and rebuild/restore operations stay on official surfaces (Console, API, or
   `hcloud` directly), and restores are proven only by a rehearsal, never by
   backup existence alone.
6. Knowledge: `docs/KNOWLEDGE-PACK.md`. The attachable pack is
   `knowledge/hetzner/pack.json` (schema `legends.knowledge-pack/v1`).
   Attachment is an explicit scoped action through the existing Empire
   engine. Installation never writes to a vault implicitly.

## Adjacent official upstream surfaces (not wrapped)

- `hcloud v1.71.0+`: `hcloud server screenshot` and local VNC port forwarding
  for direct out-of-band server diagnostics.
- `hcloud v1.72.0` / `v1.72.1`: experimental Hetzner Inference management API
  (manage Inference Tokens and list models at `api.hetzner.com`; inference
  requests target `inference.hetzner.com`; API GA `2026-12-01`).
- Official Python SDK reference: `hetznercloud/hcloud-python` (`v2.28.0`, not
  a dependency of this stdlib runtime).

## Runbook index

- `docs/CTO-SIZING-AND-SNIPING.md`: Fractional CTO tier ladder (`CX23` -> `CX33` -> `CX43` -> `CX53`), `x86` vs `ARM64` (`CAX`), European `eu-central` (`fsn1`, `nbg1`, `hel1`) Cost-Optimized rules, in-place rescale mechanics, and rate-limit-safe sniping (`radar` and `server snipe`).
- `docs/ONBOARDING.md`: generic setup on Windows, macOS, and Linux.
- `docs/AUTH.md`: tokens, named contexts, multi-project use, token safety.
- `docs/SSH-BOOTSTRAP.md`: SSH keys, cloud-init specifics, rebuild access,
  bootstrap verification.
- `docs/PREFLIGHT.md`: plans, live preflight, image and type availability.
- `docs/LIVE-CANARY.md`: bounded provisioning, bootstrap and cleanup rehearsal.
- `docs/BACKUPS.md`: backups vs snapshots, read-only inventory, rebuild semantics, restore proof.
- `docs/COOLIFY-BOUNDARY.md`: optional Coolify app ownership boundary.
- `docs/TROUBLESHOOTING.md`: auth, SSH, plans, API changes, rescue, support.
- `docs/API-CHANGES.md`: recent official API changes with dates and links.
- `docs/LIMITATIONS.md`: honest scope limits and untested items.
- `docs/SOURCES.md`: every official source used, with observation dates.
- `docs/KNOWLEDGE-PACK.md`: pack identity, attach, update, ownership.

## Evidence rules

- Keep Windows, macOS, and Linux evidence distinct. Keep live reads, live
  canaries, mocked writes, and untested claims distinct.
- Save receipts, plans, and user configuration outside installed sources.
- Never record tokens, private inventories, server addresses from private
  estates, or customer data in the repository or the knowledge pack.
- Quote receipt `status` values exactly; `uncertain_*` is not success.

## EDR and Security Guardrails

- Never spawn hidden consoles, execution-policy bypass shell wrappers, or background localhost daemons.
- Never read local browser profile databases, DPAPI stores, or third-party credential stores.
- Never follow symlinks when reading or writing plans, user-data, or operational receipts (`--out`, `--plan`, `--user-data`, `--receipt`); refuse symlinked targets and existing output files rather than overwriting them.
- Use only the explicit `HCLOUD_TOKEN` environment variable or a named `hcloud` context (`--context`), and never pass secret values on command lines or write them into receipts.

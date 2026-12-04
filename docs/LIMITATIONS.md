# Honest limitations

What `legends-hetzner` does not do, what is untested, and where to check
instead.

## Provisioning

- Live provisioning has a validated disposable Windows-client canary:
  create/readback, SSH, cloud-init and cleanup of an Ubuntu 24.04 server.
  This does not validate live writes from macOS/Linux clients, every
  image/type/location combination, application health, or backup restores.
  See `docs/VALIDATION.md`.
- Read-only `images`, `snapshots`, and `backups` inventory is supported.
  Mutating backup or snapshot operations (enabling backups, taking or
  deleting snapshots, rebuilding or restoring servers), as well as rescue,
  firewalls, networks, load balancers, DNS, volumes, SSH key writes,
  `server screenshot`, local VNC port forwarding, and Hetzner Inference API
  management stay on their official surfaces: Console, API, or `hcloud`
  directly.

## Evidence status

- The install steps, CLI behavior, and product facts in these docs were
  researched from official sources on 2026-10-09 and refreshed through
  2026-12-03 (see `docs/SOURCES.md`).
  Measured platform evidence is in `docs/VALIDATION.md`, including the
  Windows pass with Python 3.11.7 and real `hcloud` 1.61.0 and 1.70.1
  (offline and live readiness, inventory, catalog reads, and live `radar`
  stock sweeps). Upstream `hcloud v1.72.1` and new read-only/guard surfaces
  are verified by mocked hermetic unit tests until live battle-tested.
- Changelog facts are current through the December 2026 entries observed
  (`2026-12-03`). Always re-check `https://docs.hetzner.cloud/changelog`
  before release-grade claims.
- Relative tier sizing in `docs/CTO-SIZING-AND-SNIPING.md` reflects
  Fractional CTO guidance; always read live per-location prices and
  availability through `legends-hetzner radar` or `catalog` at decision time.

## MCP

- No official MCP identified in reviewed official sources as of
  2026-12-03. The check re-enumerated public repositories under the official
  `hetznercloud` organization (no MCP/agent/skill/ai repository listed) and
  reviewed prior web searches surfacing only community projects (ledger
  sources 28-31). This is a qualified inference, not an exhaustive proof of
  absence. Community MCP projects are not required, bundled, or endorsed by
  this module. Agent access works through the wrapper, `hcloud`, and the API
  docs.

## Metadata and user data

- Server Metadata is official: the API reference documents it, and the
  changelog names `/hetzner/v1/*` as the officially documented routes
  (2026-06-30). Read exact paths from the Server Metadata section of the
  API reference
  (`https://docs.hetzner.cloud/reference/cloud#description/server-metadata`).
- The EC2-compatible metadata routes (`/2009-04-04/...`, `/latest/...`)
  were removed on 2026-08-01 per the official changelog. Do not build on
  them.
- Metadata serves user data back (the removed routes included user-data
  paths), so user data is visible to its server. It is a bootstrap
  channel, not a secret store.

## Knowledge attachment

- Attaching the knowledge pack needs the existing Empire transaction
  engine from `legends-empire`; it is not reimplemented here.
- Native Windows attachment requires Empire 0.3.1+, Python 3.11+ and a
  supported local NTFS vault with stable file identities and restorable
  current-user security descriptors. Network shares, synced folders,
  reparse paths and unsupported security layouts are refused or outside
  the supported scope. See `docs/KNOWLEDGE-PACK.md`.
- macOS, Linux and WSL use persistent POSIX permissions; mounted Windows
  drives under WSL require DrvFS metadata. Preview and apply in the same
  environment. Windows process-crash recovery is supported; equivalent
  power-loss durability is not claimed. There is no direct-write installer.
- Pack hashes prove content identity, not truth. Imported Markdown stays
  reference material under the owner instructions.

## Product boundaries

- The module is independent software, not an official Hetzner product, and
  is not affiliated with Hetzner (see `THIRD_PARTY_NOTICES.md`).
- Coolify is optional and separately owned; the module never manages inside
  Coolify (see `docs/COOLIFY-BOUNDARY.md`).
- Hetzner images, types, and locations change over time. A passing
  preflight is a point-in-time statement, not a durability promise.

# Limitations

- Live provisioning has a validated disposable Windows-client canary:
  Ubuntu 24.04 server creation/readback, SSH, cloud-init and cleanup.
  This does not validate live writes from macOS/Linux clients, every
  image/type/location combination, application health, or backup restores.
- Read-only `images`, `snapshots`, and `backups` inventory is supported.
  Mutating backup/snapshot operations, rebuilds, rescue, firewalls, networks,
  load balancers, DNS, volumes, SSH key writes, `server screenshot`, local
  VNC port forwarding, and Hetzner Inference API commands stay on official
  surfaces directly.
- Facts here were researched from official sources on 2026-10-09 and refreshed
  through 2026-12-03 (see `sources.md`). Measured platform evidence is in
  `docs/VALIDATION.md`, including the Windows live read-only pass with real
  `hcloud` 1.61.0 and 1.70.1 and live `radar` stock sweeps.
- Re-check `https://docs.hetzner.cloud/changelog` before release-grade
  claims. Relative tier sizing in `cto-sizing-and-sniping.md` is Fractional
  CTO guidance; always read live per-location prices and availability via
  `legends-hetzner radar` or `catalog` at decision time.
- MCP: no official MCP identified in reviewed official sources as of
  2026-12-03 (org enumeration plus prior web search surfaced community
  projects only). Qualified inference, not exhaustive proof. No MCP is
  required, bundled, or endorsed.
- Server Metadata is official with documented `/hetzner/v1/*` routes;
  EC2-compatible routes were removed 2026-08-01. Metadata serves user
  data back, so user data is a bootstrap channel, not a secret store.
- Pack attach: native Windows requires Empire 0.3.1+, Python 3.11+ and a
  supported local NTFS vault with stable file identities and restorable
  current-user ACLs. No network shares, synced folders or reparse paths.
  macOS/Linux/WSL use persistent POSIX permissions. Preview and apply in
  the same environment. Windows process-crash recovery does not imply
  power-loss durability. No direct-write installer. Pack hashes prove
  content identity, not truth.
- This module is independent software, not an official Hetzner product.
  Coolify is optional and separately owned; the module never manages
  inside it. A passing preflight is point-in-time, not a promise.

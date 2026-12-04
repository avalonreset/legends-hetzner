# Changelog

## 0.2.0 - 2026-12-03

- Add semantic version parsing and security-floor checks to `legends-hetzner doctor`: flags `hcloud` builds older than `v1.70.2` (Go `CVE-2026-111943`) as `HCLOUD_SECURITY_FLOOR` and builds older than `v1.72.0` (latest verified `v1.72.1`) as `HCLOUD_UPDATE_RECOMMENDED` via non-fatal `warnings[]` without breaking offline readiness.
- Add safe read-only `images [--type all|system|app|snapshot|backup] [--arch any|x86|arm]`, `snapshots [--arch any|x86|arm]`, and `backups [--arch any|x86|arm]` inventory subcommands over `hcloud image list`, with secret redaction, strict JSON shape checks, read-only REST `image.deprecation` enrichment (`enrich_images_via_rest` in token mode when older `hcloud` binaries omit `deprecation`), and storage/deprecation summaries (zero mutations).
- Add offline and preflight image lifecycle guards for retired `debian-11` (and retired IDs `45557056`, `103907373`, unavailable since `2026-11-30`, exiting with `IMAGE_UNAVAILABLE`) plus deprecation warnings in `server plan` and `image_not_deprecated` preflight blocking for `fedora-43` (and IDs `342035601`, `342035605`, deprecated `2026-11-12`, unavailable after `2027-02-09`).
- Format `PreflightBlocked` stderr output in `server create` and `server snipe` with `[FAIL]` checks prominently listed before `[PASS]` checks.
- Add machine-discoverable root `routes.json` (`legends.routes/v1`), expose `routes`/`routes_exists` in `legends-hetzner resources`, package `routes.json` in wheels/sdists, and validate it in `scripts/check_release.py`.
- Refresh upstream pins and changelog docs (`docs/CLI-CONTRACT.json`, `docs/SOURCES.md`, `docs/API-CHANGES.md`, `docs/LIMITATIONS.md`, `docs/AGENT-RECIPE.md`, `docs/BACKUPS.md`, `docs/ONBOARDING.md`, `docs/PREFLIGHT.md`, `docs/TROUBLESHOOTING.md`, and the 16-file knowledge pack) through `2026-12-03`: `hcloud v1.72.1`, `hcloud-python v2.28.0`, HTTP `Link` header deprecation (`2026-10-12`), network subnet type `server` deprecation (`2026-10-15`), volumes `assignee` (`2026-10-27`), `deprecated` boolean removal (`2026-11-02`), `fedora-43` deprecation (`2026-11-12`), `debian-11` removal (`2026-11-30`), `fedora-45` availability and Hetzner Inference API GA (`2026-12-01`). Replace dead RSS feed citations with `https://docs.hetzner.cloud/changelog` and remove stale internal version labels.
- Enforce `* text=auto eol=lf` in `.gitattributes`.

## 0.1.8 - 2026-12-02

- Ship canonical `cto-legends.com` homepage/documentation URLs, sync vendored `cto-legends` router skill pin (`ff90a8bd2348`), and standardize release artifact checksums.

## 0.1.7 - 2026-11-22

- Sync vendored `cto-legends` router skill pin (`69ddc4f68faa`), enforce LF line endings via `.gitattributes`, and standardize release artifact checksums.

## 0.1.6 - 2026-11-21

- Add `scripts/render_cards.py` and outlined Legends Font `r1` SVG design cards under `assets/cards/r1/` (`slot-1-agent-handoff.svg`, `slot-2-three-pillars.svg`, `slot-3-plain-english-chains.svg`, `slot-4-hetzner-architecture.svg`, `slot-5-adhoc-vs-hetzner.svg`, `slot-7-message-avalon-reset.svg`, `slot-collection-star-shrine.svg`), removing duplicate root `assets/collection-star-shrine.svg`.
- Rewrite `README.md` to the evergreen CTO Legends visual architecture standard with plain-english operator chains, two-chamber radar/sniper architecture breakdown, 4-row ad-hoc vs hash-locked VPS comparison table, and collapsible `<details>` reference drawers.
- Synchronize package metadata, CLI contract, knowledge pack version, and release gate to `0.1.6`.

## 0.1.5 - 2026-11-11

- Harden `enrich_server_types_via_rest` in `legends_hetzner/hcloud.py` with `urllib.request.ProxyHandler({})` and `_NoRedirectHandler` to reject HTTP redirects fail-closed, ignore ambient proxy environment variables, and read `_MAX_REST_BYTES + 1` to reject truncated oversized responses (`CWE-918`, `CWE-522`).
- Remove direct Python scraping of third-party `%APPDATA%/hcloud/cli.toml` and `~/.config/hcloud/cli.toml` credential stores per Windows 11 EDR Gate Law 3 (`CWE-59`); REST enrichment uses `HCLOUD_TOKEN` from `os.environ` exclusively while `--context` authentication stays inside the official `hcloud` CLI subprocess.
- Enforce strict identifier validation (`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`, rejecting leading `-` and control characters) across `server_type`, `location`, `image`, `ssh_keys`, `labels`, `context`, `radar` filters, and `describe` selectors, and pass `--` before positional selectors in `hcloud server describe` (`CWE-88`).
- Enforce full ancestor-chain symlink/reparse refusal (exempting macOS `/var`, `/tmp`, `/etc`), Windows Controlled Folder Access (CFA) folder refusal, bounded `<= 1 MB` (`O_NOFOLLOW`) plan reads with duplicate-JSON-key rejection, `st_size <= 32768` user-data checks before read, and atomic `O_CREAT | O_EXCL` plan and receipt writes (`CWE-59`, `CWE-367`).
- Document `--allow-unavailable` on `server preflight`, `server create`, and `server snipe` in `docs/AGENT-RECIPE.md`; add `PRIVACY.md`; update `MANIFEST.in`, `setup.py`, `.github/workflows/checks.yml`, and `scripts/check_release.py`.

## 0.1.4 - 2026-11-05

- Add symlink refusal (`is_symlink()`) across `--out`, `--plan`, `--user-data`, and `--receipt` file paths (`CWE-59`) with unit test coverage.
- Add `.legends-module`, `docs/router-provenance.json`, `assets/manifest.json`, and `scripts/smoke_installed_resources.py` to match the CTO Legends ecosystem module contract.
- Upgrade `scripts/check_release.py`, `AGENTS.md`, and `docs/AGENT-RECIPE.md` with Windows Defender / EDR anti-ransomware guardrails, raster metadata verification, and em/en-dash enforcement.
- Pin `avalonreset/legends-empire` `v0.3.4` (`1ede96ad670b60b215b66457369691da6c61d017`) in `.github/workflows/checks.yml`.

## 0.1.3 - 2026-10-31

- Add `legends-hetzner radar` for read-only Cost-Optimized (`CX`/`CAX`) stock sweeps across `fsn1`, `nbg1`, and `hel1`, Fractional CTO tier ranking (`cx43` -> `cx33` -> `cx23` -> `cx53`), and rate-limit-safe watch polling (`--interval >= 30`s with random jitter and bounded `--max-polls`).
- Add `legends-hetzner server snipe` to watch capacity for a reviewed, hash-pinned plan at safe jittered intervals (`>= 30`s), fail fast on any non-capacity preflight issue, and execute at most one `hcloud server create` invocation when confirmed `available=true` stock opens.
- Add automatic read-only REST server-type availability enrichment (`GET /v1/server_types`) when running against older `hcloud` binaries (such as `1.61.0`) that omit `locations[].available` and `category` from `hcloud server-type list -o json`.
- Ship Fractional CTO hardware selection and sniping documentation in `docs/CTO-SIZING-AND-SNIPING.md` and `knowledge/hetzner/vault/cto-sizing-and-sniping.md` covering `x86` (`CX`) vs `ARM64` (`CAX`), European `eu-central` budget locations, the `CX23` -> `CX33` -> `CX43` -> `CX53` ladder, 4 GB swapfile guidance for starter seats, single-box consolidation, and in-place rescale rules.

## 0.1.2 - 2026-10-29

- Raise minimum supported Python runtime to Python 3.11 (`requires-python = ">=3.11"`) across package metadata, offline `doctor` checks, `scripts/check_release.py`, knowledge pack docs, and multi-OS CI.
- Harden `.github/workflows/checks.yml` with 40-character commit SHA action pins and upgrade `pip>=26.2.2` before package installation.

## 0.1.1 - 2026-10-09

- Record the disposable live provisioning canary: a Windows client created
  an Ubuntu 24.04 server, verified readback, SSH and cloud-init, then
  removed the canary resources and temporary private key.
- Replace provisional write-support labels with the precise validated
  scope; provider execution behavior is unchanged.
- Add a reproducible canary procedure with identity-checked cleanup and
  explicit SSH host-key verification limits.
- Refresh the versioned knowledge reference pack.
- Enable the optional attachment acceptance check for native Windows with
  Empire 0.3.1+, and exercise the installed wheel's pack on all three
  operating systems in a separate Python 3.11 CI matrix.

## 0.1.0 - 2026-10-09

First public release as **legends-hetzner**.

- Portable Python 3.10+ runtime over the external official `hcloud` CLI.
- Offline readiness, explicit authentication, live inventory and catalog.
- Content-hashed server plans, read-only preflight and guarded creation.
- Source-cited onboarding, SSH, backups and troubleshooting references.
- Optional versioned Empire knowledge pack with user-edit preservation.
- One shared `cto-legends` skill and an on-demand module recipe.

Live server creation is experimental: offline mutation tests do not prove a
successful disposable-server lifecycle. See [validation](docs/VALIDATION.md)
for the precise tested scope.

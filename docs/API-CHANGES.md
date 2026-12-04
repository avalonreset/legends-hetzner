# Recent official API changes

Focused digest for this module's scope: servers, images, snapshots, backups,
server types, locations, SSH keys, user data, catalog shapes, and adjacent
deprecations affecting operators. Source is the Hetzner Cloud API changelog
(`https://docs.hetzner.cloud/changelog`), observed through 2026-12-03. Every
link below is an anchor from that page. Refresh this digest before each
release. Check `https://docs.hetzner.cloud/changelog` directly for updates
(older RSS URLs such as `docs.hetzner.cloud/changelog/rss.xml` return HTTP 404).

Out of scope for wrapper writes: load balancers, DNS, networks, firewalls,
volumes, storage, certificates, object storage, and Hetzner Inference API
have no mutating wrapper commands here. Key deprecation entries for networks,
volumes, and Inference GA are noted below for operator awareness; read the
full changelog before managing those resources directly.

## Must-handle changes

| Date | Entry | Why it matters here |
|---|---|---|
| 2026-11-02 | [Field `deprecated` removed](https://docs.hetzner.cloud/changelog#2026-11-02-removed-the-deprecated-field) | Legacy `deprecated` boolean removed on Images, Server Types, and Load Balancer Types. Verified `_is_deprecated()` in `legends_hetzner/servers.py` and `inventory.py` reads the `deprecation` dict first and only falls back to `deprecated`. |
| 2026-10-12 | [HTTP `Link` pagination header deprecated](https://docs.hetzner.cloud/changelog#2026-10-12-link-header-deprecation) | Removal scheduled 2027-04-01. Verified `legends_hetzner/hcloud.py` paginates REST calls via `meta.pagination.next_page`, never `Link` headers. |
| 2026-10-01 | [Data Center endpoints return HTTP 410 Gone](https://docs.hetzner.cloud/changelog#2026-10-01-datacenters-removed) | Datacenter endpoints are removed. Plan and preflight use locations only. |
| 2026-09-08 | [Field `deprecated` will be removed](https://docs.hetzner.cloud/changelog#2026-09-08-removing-the-deprecated-field) | Advance notice for the 2026-11-02 removal above. |
| 2026-07-01 | [Remove Datacenters properties for Primary IPs and Servers](https://docs.hetzner.cloud/changelog#2026-07-01-removing-datacenters) | Server objects no longer carry datacenter properties. |
| 2026-06-02 | [Deprecation Data Center endpoints](https://docs.hetzner.cloud/changelog#2026-06-02-datacenters-deprecated) | Announcement behind the 2026-10-01 removal. |
| 2026-04-30 | [All GET /\<resource>/{id}/actions/{action_id} operations are deprecated](https://docs.hetzner.cloud/changelog#2026-04-30-deprecate-get-resource-action-endpoints) | If readback polls single actions this way, it needs a migration path. |
| 2026-04-22 | [Leading whitespace characters in SSH Keys are invalid](https://docs.hetzner.cloud/changelog#2026-04-22-ssh-key-validation) | Trim key material before registering keys. |
| 2026-04-01 | [Datacenter server_types information and recommendation fields are deprecated](https://docs.hetzner.cloud/changelog#2026-04-01-datacenter-deprecations) | Do not parse datacenter-nested type info or recommendation fields. |
| 2025-12-16 | [Phasing out Datacenters in favor of Locations for Primary IPs and Servers](https://docs.hetzner.cloud/changelog#2025-12-16-phasing-out-datacenters) | Announcement behind the datacenter removals. Prefer locations everywhere. |
| 2025-09-24 | [Per Location Server Types](https://docs.hetzner.cloud/changelog#2025-09-24-per-location-server-types) | Type availability is per location (`server_types[].locations[]` with availability). Preflight must check type-in-location, not type alone. |

Note: both the per-location availability shape and the `deprecated` to
`deprecation` migration affect catalog parsing. Preflight checks the live
API; this digest only points at the change.

## Adjacent resource deprecations and platform releases

| Date | Entry | Why it matters here |
|---|---|---|
| 2026-12-01 | [Hetzner Inference API GA](https://docs.hetzner.cloud/changelog#2026-12-01-inference-api) | New Hetzner Inference API (`api.hetzner.com` management, `inference.hetzner.com` requests). Experimental CLI commands shipped in `hcloud v1.72.0` / `v1.72.1`; outside this wrapper's server scope. |
| 2026-10-27 | [Volumes allow generic resource targets (`assignee`)](https://docs.hetzner.cloud/changelog#2026-10-27-volumes-allow-generic-resource-targets) | Volumes gain an `assignee` property; legacy `server` property is deprecated and scheduled for removal 2027-10-27. |
| 2026-10-15 | [Network subnet type `server` deprecated](https://docs.hetzner.cloud/changelog#2026-10-15-server-subnet-type-deprecation) | Network subnet type `server` is deprecated with removal scheduled 2027-04-15; use `cloud` when configuring private networks directly. |

## Server metadata and boot

| Date | Entry | Why it matters here |
|---|---|---|
| 2026-08-01 | [EC2-compatible routes for Server Metadata were removed](https://docs.hetzner.cloud/changelog#2026-08-01-removed-metadata-routes) | Do not build on EC2-style metadata paths. |
| 2026-06-30 | [EC2-compatible routes for Server Metadata are deprecated](https://docs.hetzner.cloud/changelog#2026-06-30-deprecated-metadata-routes) | Names `/hetzner/v1/*` as the officially documented routes; EC2 routes removed 2026-08-01. |
| 2026-05-18 | [Private Networks auto-configuration is available via cloud-init](https://docs.hetzner.cloud/changelog#2026-05-18-private-network-auto-configuration-via-cloud-init) | Relevant to user-data design for private networks. |
| 2026-01-16 | [user_data now available for Server rebuilds](https://docs.hetzner.cloud/changelog#2026-01-16-server-rebuild-with-user-data) | Rebuilds accept user data; see `docs/SSH-BOOTSTRAP.md`. |

## Server types

| Date | Entry | Why it matters here |
|---|---|---|
| 2025-10-16 | [New Server Types](https://docs.hetzner.cloud/changelog#2025-10-16-new-server-types-with-categories) | Current type lineup with categories. |
| 2025-10-16 | [Old Server Types with shared vCPUs are deprecated](https://docs.hetzner.cloud/changelog#2025-10-16-server-types-deprecated) | Avoid old shared-vCPU types in new plans. |
| 2025-08-25 | [Category for Server Types](https://docs.hetzner.cloud/changelog#2025-08-25-category-for-server-types) | Catalog shape carries a category field. |

## Image lifecycle

| Date | Entry | Why it matters here |
|---|---|---|
| 2026-12-01 | [Fedora 45 image is now available](https://docs.hetzner.cloud/changelog#2026-12-01-fedora-45-now-available) | Current image option (IDs `463322880` x86, `463322912` arm). |
| 2026-11-30 | [Debian 11 image is unavailable for new orders](https://docs.hetzner.cloud/changelog#2026-11-30-debian-11-image-is-unavailable-for-new-orders) | Retired (IDs `45557056` x86, `103907373` arm). `legends-hetzner server plan` and `server preflight` guard and block `debian-11` for new servers; use `debian-12`, `debian-13`, or `ubuntu-24.04`. |
| 2026-11-12 | [Fedora 43 image is deprecated](https://docs.hetzner.cloud/changelog#2026-11-12-fedora-43-image-is-deprecated) | Unavailable for new servers after 2027-02-09 (IDs `342035601` x86, `342035605` arm). Wrapper warns in `server plan` and blocks in `server preflight`; prefer `fedora-44` or `fedora-45`. |
| 2026-08-31 | [Debian 11 image is deprecated](https://docs.hetzner.cloud/changelog#2026-08-31-debian-11-image-is-deprecated) | Advance notice behind the 2026-11-30 removal above. |
| 2026-07-30 | [OpenSUSE 15 image is unavailable for new servers](https://docs.hetzner.cloud/changelog#2026-07-30-opensuse-15-image-is-unavailable-for-new-orders) | Do not plan on it. |
| 2026-06-30 | [Fedora 42 image is unavailable for new servers](https://docs.hetzner.cloud/changelog#2026-06-30-fedora-42-image-is-unavailable-for-new-orders) | Do not plan on it. |
| 2026-05-18 | [Fedora 44 and Ubuntu 26.04 are now available](https://docs.hetzner.cloud/changelog#2026-05-18-fedora-44-and-ubuntu-2604-now-available) | Current image options. |
| 2026-04-30 | [OpenSUSE 15 image is deprecated](https://docs.hetzner.cloud/changelog#2026-04-30-opensuse-15-image-is-deprecated) | Announcement behind the 2026-07-30 removal. |
| 2026-03-30 | [Fedora 42 image is deprecated](https://docs.hetzner.cloud/changelog#2026-03-30-fedora-42-image-is-deprecated) | Announcement behind the 2026-06-30 removal. |
| 2026-02-05 | [Fedora 41 image is unavailable for new servers](https://docs.hetzner.cloud/changelog#2026-02-05-fedora-41-image-is-unavailable-for-new-orders) | Do not plan on it. |
| 2025-12-18 | [Fedora 43 and openSUSE Leap 16 now available](https://docs.hetzner.cloud/changelog#2025-12-18-fedora-43-and-opensuse-16-now-available) | Note `fedora-43` was deprecated 2026-11-12 (unavailable after 2027-02-09). |
| 2025-10-28 | [Fedora 41 image is deprecated](https://docs.hetzner.cloud/changelog#2025-10-28-fedora-41-image-is-deprecated) | Announcement behind the 2026-02-05 removal. |
| 2025-08-01 | [Ubuntu 20.04 is unavailable for new orders](https://docs.hetzner.cloud/changelog#2025-08-01-ubuntu-2004-is-unavailable-for-new-orders) | Do not plan on it. |

## App boundary

- 2024-11-05, entry "New App: Coolify.io" on the changelog page
  (`https://docs.hetzner.cloud/changelog`). No deep anchor is shipped for
  this row because none was captured during research; find it by date and
  title on the page. See `docs/COOLIFY-BOUNDARY.md`.

Preflight always checks the live catalog; this digest is a pointer, not a
substitute.

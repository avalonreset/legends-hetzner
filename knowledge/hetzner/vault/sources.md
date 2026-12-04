# Sources

Ledger for this shelf. Product docs observed 2026-10-09; API changelog, CLI
releases, SDK references, and MCP enumeration re-verified through 2026-12-03.
Official sources are authoritative; community sources are labeled and never
the basis for a guarantee.

## Official API and CLI

- API reference: `https://docs.hetzner.cloud/`
- Changelog (canonical HTML; older RSS URLs like `rss.xml` return HTTP 404):
  `https://docs.hetzner.cloud/changelog`
- CLI repo: `https://github.com/hetznercloud/cli`
- CLI releases (latest verified v1.72.1, 2026-12-03; security floor v1.70.2
  for CVE-2026-111943; v1.71.0 `server screenshot` + local VNC port forwarding;
  v1.72.0 experimental Inference API at `api.hetzner.com` / `inference.hetzner.com`):
  `https://github.com/hetznercloud/cli/releases/latest`
- Setup tutorial (dated 2026-09-07):
  `https://github.com/hetznercloud/cli/blob/main/docs/tutorials/setup-hcloud-cli.md`
- Command manual: `https://github.com/hetznercloud/cli/tree/main/docs`
- API token doc:
  `https://docs.hetzner.com/cloud/api/getting-started/generating-api-token/`
- Org repos (re-checked 2026-12-02, none MCP-named):
  `https://api.github.com/orgs/hetznercloud/repos?per_page=100`

## Official product docs

- Servers hub: `https://docs.hetzner.com/cloud/servers/`
- Servers FAQ: `https://docs.hetzner.com/cloud/servers/faq/`
- Backups:
  `https://docs.hetzner.com/cloud/servers/getting-started/enabling-backups/`
- Snapshots:
  `https://docs.hetzner.com/cloud/servers/getting-started/taking-snapshots/`
- Rescue:
  `https://docs.hetzner.com/cloud/servers/getting-started/rescue-system/`
- Console: `https://docs.hetzner.com/cloud/servers/getting-started/vnc-console/`
- Apps docs: `https://docs.hetzner.com/cloud/apps`

## Official community, apps, libraries

- Apps repo: `https://github.com/hetznercloud/apps`
- Coolify app README:
  `https://github.com/hetznercloud/apps/blob/main/apps/hetzner/coolify/README.md`
- cloud-config tutorial:
  `https://community.hetzner.com/tutorials/basic-cloud-config/`
- SSH how-to: `https://community.hetzner.com/tutorials/howto-ssh-key`
- Python lib (`hcloud-python` v2.28.0, 2026-12-02; reference only):
  `https://github.com/hetznercloud/hcloud-python`
- Go lib: `https://github.com/hetznercloud/hcloud-go`
- Terraform provider:
  `https://github.com/hetznercloud/terraform-provider-hcloud`

## Upstream cloud-init

- `https://cloudinit.readthedocs.io/en/latest/topics/examples.html`
- `https://help.ubuntu.com/community/CloudInit`

## Community MCP (not official, not required)

- `https://github.com/Xodus-CO/hcloud-mcp`
- `https://github.com/dkruyt/mcp-hetzner`
- `https://github.com/mguttmann/the-real-hetzner-mcp`
- `https://pypi.org/project/hetzner-mcp/`

Finding: no official MCP identified in reviewed official sources as of
2026-12-03. Qualified inference, not exhaustive proof of absence.

## Module and Empire contracts

- Pack contract:
  `https://github.com/avalonreset/cto-legends/blob/main/docs/MODULE-KNOWLEDGE.md`
- Wrapper syntax and route catalog: `docs/CLI-CONTRACT.json` and `routes.json`
  in the installed module.
- Attach engine: `legends-empire` knowledge-packs doc:
  `https://github.com/avalonreset/legends-empire/blob/main/docs/knowledge-packs.md`

## Console pointers

- `https://console.hetzner.com/` (also `https://console.hetzner.cloud/`)
- `https://accounts.hetzner.com/account/mail`
- `https://console.hetzner.com/support`
- `https://console.hetzner.com/limits`

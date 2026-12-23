# Development setup

This doc covers two distinct setups: developing the **client library**
(pure Python, no QGIS) and developing the **QGIS plugin** (loaded into
a running QGIS).

## 1. Client library

This is the simplest setup. You only need Python 3.10+.

```bash
git clone https://github.com/palavido-dev/gratis-gis-qgis
cd gratis-gis-qgis
python -m venv .venv
.\.venv\Scripts\activate     # PowerShell
# or: source .venv/bin/activate   # macOS/Linux
pip install -e ".[dev]"
```

Run the client unit tests:

```bash
pytest tests/client
```

Run lint and type-check:

```bash
ruff check src tests
mypy
```

## 2. QGIS plugin

The plugin loads from QGIS's plugin directory. You can develop against
a live QGIS instance by symlinking (or copying) the plugin folder into
your QGIS user plugins directory.

### Find your plugin directory

- **Windows:** `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins`
- **macOS:** `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins`
- **Linux:** `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins`

### Symlink the plugin (development workflow)

From the repo root:

```powershell
# Windows PowerShell, run as admin so the symlink works
$dst = "$env:APPDATA\QGIS\QGIS3\profiles\default\python\plugins\gratisgis"
New-Item -ItemType SymbolicLink -Path $dst -Target "$PWD\src\gratisgis_qgis"
```

```bash
# macOS/Linux
ln -s "$PWD/src/gratisgis_qgis" \
  ~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/gratisgis
```

Then launch QGIS, open `Plugins > Manage and Install Plugins`, switch
to the `Installed` tab, and enable `GratisGIS`.

### Reload during development

The QGIS Plugin Reloader plugin (also installable from the official
QGIS Plugin Repository) lets you reload the GratisGIS plugin without
restarting QGIS. Highly recommended during development.

### Targeting a local portal

Open `Plugins > GratisGIS > Manage GratisGIS connections...` and
click `New`. Enter the portal URL of your dev portal
(`http://localhost:3000` for a default local stack) and uncheck
`Verify TLS certificates` if you're hitting a self-signed dev
host. Click `Save & Sign in`.

The plugin fetches `<portal>/api/portal-info` to learn the OIDC
issuer, opens your default browser for the PKCE handshake, then
stores the tokens in the QGIS auth manager. You should not need
to enter a Keycloak URL, realm name, or client ID anywhere; the
discovery endpoint serves them. On subsequent saves, the plugin
re-fetches discovery so portal-side reconfig propagates without a
manual edit.

## 3. Running tests inside QGIS

(Coming with Phase 1.) Tests that require QGIS APIs (providers,
Browser panel) run via `pytest-qgis`. See `tests/qgis/` for the
fixtures setup once that lands.

## Publishing a release to the QGIS catalog

Publishing a (non pre-release) GitHub release named `vX.Y.Z` runs the
"Publish to QGIS catalog" workflow. It builds `gratisgis_qgis-X.Y.Z.zip`
from the tag's exact commit, fails if a zip attached to the release
differs from that build (attaching the build when there is none), checks
that `metadata.txt` says `X.Y.Z`, and uploads it to plugins.qgis.org with
`scripts/upload_to_catalog.py`. The QGIS team may still need to approve
the version, as with a manual upload.

- The upload token is the secret `QGIS_CATALOG_TOKEN` in the environment
  `qgis-catalog`, which only runs on `v*.*.*` tags. It is deliberately not
  a repository secret, which any branch workflow could read. Without it
  the workflow prints a warning and uploads nothing.
- A version already in the catalog is skipped, so re-runs are safe. This
  relies on the catalog's "already exists ... version number" message for
  versions still waiting for approval.
- Dry run (the default for manual runs, any branch):
  `gh workflow run publish-catalog.yml -f tag=vX.Y.Z`
- Manual real upload, for a tag that contains this workflow:
  `gh workflow run publish-catalog.yml --ref vX.Y.Z -f tag=vX.Y.Z -f dry_run=false`
- Pre-releases such as `v1.0.8-test` are never published to the catalog.

### One-time repository setup (owner, from a signed-in `gh`)

```
# 1. Environment that only release tags can use
gh api -X PUT repos/palavido-dev/gratis-gis-qgis/environments/qgis-catalog \
  -F 'deployment_branch_policy[protected_branches]=false' \
  -F 'deployment_branch_policy[custom_branch_policies]=true'
gh api -X POST repos/palavido-dev/gratis-gis-qgis/environments/qgis-catalog/deployment-branch-policies \
  -f name='v*.*.*' -f type=tag

# 2. Only repository admins can create, move or delete v* tags
gh api -X POST repos/palavido-dev/gratis-gis-qgis/rulesets --input - <<'JSON'
{"name":"release tags are permanent","target":"tag","enforcement":"active",
 "conditions":{"ref_name":{"include":["refs/tags/v*"],"exclude":[]}},
 "rules":[{"type":"creation"},{"type":"update"},{"type":"deletion"}],
 "bypass_actors":[{"actor_id":5,"actor_type":"RepositoryRole","bypass_mode":"always"}]}
JSON

# 3. Remove the old repository-level secret
gh secret delete QGIS_PLUGINS_TOKEN --repo palavido-dev/gratis-gis-qgis
```

Then create a fresh token at
`https://plugins.qgis.org/plugins/gratisgis_qgis/tokens/`, add it at
`https://github.com/palavido-dev/gratis-gis-qgis/settings/environments`
(qgis-catalog, Add environment secret, name `QGIS_CATALOG_TOKEN`), and delete
the old token on the same catalog page.

The tag ruleset means only repository admins can create `v*` tags (so
nobody can tag an unreviewed commit to reach the token) and nobody can move
or delete one. Every release so far was tagged by the owner, so tagging
`v1.0.x` and `v1.0.x-test` works as today. Retiring a mistaken tag needs an
admin bypass.

The catalog's web form asks six confirmations (zip structure, repo matches
the zip, English description, valid links, tested, contact email). The
upload API does not ask them; each automatic upload stands in for them, so
treat them as the release checklist before publishing.

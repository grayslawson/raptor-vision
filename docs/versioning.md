# Versioning and Release Train

`raptor-optics` (repository `grayslawson/raptor-vision`), Osprey, and Kestrel
share a single PEP 440 + Conventional Commits versioning standard, automated
Release PRs, and a daily nightly train.

## Single source of truth

- `pyproject.toml` (`[project].version`) holds the release version (e.g.
  `0.5.0` or `0.5.0b1`).
- `src/raptor_optics/__init__.py` reads `__version__` via
  `importlib.metadata.version("raptor-optics")` and falls back to
  `"0+vendored"` when copied directly into a consumer tree.
- `scripts/bump_version.py` computes the next release or nightly version and
  atomically updates `pyproject.toml`, the `README.md` version badge, and
  `raptor-optics@v<old>` / `raptor-vision@v<old>` install links in `README.md`
  and `docs/**/*.md`.

## Version scheme

All releases follow **PEP 440**:

| Channel | Pattern | Example | Moves `latest`? |
| --- | --- | --- | --- |
| Final release | `MAJOR.MINOR.PATCH` | `0.4.2` | Yes |
| Pre-release | `MAJOR.MINOR.PATCH(a\|b\|rc)N` | `0.5.0b1` | No |
| Nightly snapshot | `<next_release>.devYYYYMMDD` | `0.4.2.dev20261230` | No |

Nightly versions always increment the upcoming pre-release or patch number
before appending `.devYYYYMMDD`, guaranteeing strict PEP 440 ordering:

```text
0.4.1  <  0.4.2.dev20261230  <  0.4.2  <  0.5.0b1  <  0.5.0b2.dev20261231  <  0.5.0b2  <  0.5.0
```

## Automated workflows

| Workflow | Trigger | What it does |
| --- | --- | --- |
| `pr-title.yml` | Pull requests | Enforces Conventional Commit PR titles (`feat`, `fix`, `perf`, `sec`/`security`, `docs`, `build`, `packaging`, `chore`, `ci`, `test`, `style`, `refactor`). |
| `release-pr.yml` | Push to `main`, manual | Opens or refreshes a single `chore(release): prepare vX.Y.Z` PR using `scripts/bump_version.py` and pinned `git-cliff` (`cliff.toml`). Skips `chore(release):` commits to avoid loops. |
| `release.yml` | Tag push `v*`, PR (build/smoke only), manual | Verifies the tag matches `pyproject.toml`, builds wheel + sdist, runs `twine check --strict` and `scripts/smoke.py` in a clean venv, records `SHA256SUMS`, optionally publishes to PyPI via OIDC Trusted Publishing, and creates the GitHub Release with `git-cliff` notes (`--prerelease --latest=false` for `a`/`b`/`rc`). |
| `nightly.yml` | Daily `03:05 UTC`, manual | Skips if `main` has not moved since the last `nightly-*` tag (unless `force` is set). Stamps `pyproject.toml` inside the ephemeral build workspace only, builds and validates wheel + sdist, attaches artifacts and `SHA256SUMS` to an immutable `nightly-YYYYMMDD` pre-release (`--prerelease --latest=false`), and prunes nightly releases older than 14 runs. Never moves `latest` and never publishes to production PyPI. |

> [!NOTE]
> Pull requests opened by `GITHUB_TOKEN` (including automated Release PRs) do
> not automatically trigger other `pull_request` workflows. Review the diff and
> confirm checks manually before merging a Release PR.

## Nightly schedule across the linked repos

`raptor-optics` runs first so downstream repositories can pick up its latest
state in order:

1. **`raptor-optics`** — `03:05 UTC` (`nightly-YYYYMMDD` wheel/sdist pre-release)
2. **`osprey`** — `03:17 UTC` (container, wheel/sdist, HA add-on nightly image, `nightly-YYYYMMDD`)
3. **`kestrel`** — `03:37 UTC` (container, wheel/sdist with built UI, `nightly-YYYYMMDD`)
4. **`osprey-ha-apps`** — `05:23 UTC` (or immediate `repository_dispatch`)
5. **`homebrew-osprey`** — `05:41 UTC` (or immediate `repository_dispatch`)

## Optional PyPI Trusted Publishing (OIDC)

PyPI publishing in `release.yml` is disabled by default.

> [!NOTE]
> The package was renamed from `raptor-vision` to `raptor-optics` in `0.5.0`
> (the former name on PyPI belongs to an unrelated project). Only set
> `PUBLISH_PYPI=true` once Trusted Publishing is configured on PyPI for
> `raptor-optics` against this repository's `.github/workflows/release.yml` and
> GitHub environment `pypi`.

| Name | Type | Effect |
| --- | --- | --- |
| `PUBLISH_PYPI` | Repo variable (`true`) | Enables PyPI OIDC Trusted Publishing in `release.yml` (`environment: pypi`). |

## Downstream sync notes

- **`kestrel`:** pinned by git tag in Kestrel's `pyproject.toml`
  (`raptor-optics[...] @ git+https://github.com/grayslawson/raptor-vision@vX.Y.Z`).
  Update that pin when adopting a new `raptor-optics` release tag.
- **`osprey`:** vendored under `src/osprey/third_party/raptor_vision/` with
  `VERSION` and `COMMIT` marker files. Refresh with Osprey's
  `scripts/sync-raptor-vision.sh <tag-or-sha>`, which reads
  `version = "..."` directly from this repository's `pyproject.toml`.

## Local CLI usage

```sh
python scripts/bump_version.py next-release --from-commits
python scripts/bump_version.py next-nightly
python scripts/bump_version.py next-nightly --date 20261230
python scripts/bump_version.py set 0.4.2 --dry-run
python scripts/bump_version.py set 0.4.2.dev20261230 --pyproject-only
```

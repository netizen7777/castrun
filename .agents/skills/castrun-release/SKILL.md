---
name: castrun-release
description: >-
  Standard release workflow for the castrun repository. Use whenever the user
  asks to release a new version, bump versions, tag vX.Y.Z, write or refine
  CHANGELOG / GitHub Release notes, re-release/replace an existing tag, or
  update .github/workflows/release.yml.
---

# CastRun Release Workflow

Follow [docs/RELEASING.md](../../../docs/RELEASING.md) as the authoritative SOP for every release of `castrun`.

## Mandatory Rules

1. **Clean Commit History First**: Before tagging, squash fragmented CI/debug/fixup commits (when safe on unshared commits) into clean Conventional Commits (Simplified Chinese).
2. **Sync All 5 Version Manifests**: Use `python scripts/bump-version.py --set X.Y.Z` and verify with `python scripts/bump-version.py --check vX.Y.Z`.
3. **Write Curated Bilingual Release Notes in `CHANGELOG.md`**:
   - Add `## [X.Y.Z] - YYYY-MM-DD` at the top of `CHANGELOG.md` using the bilingual (English + Simplified Chinese) template in [docs/RELEASING.md](../../../docs/RELEASING.md).
   - Focus on user-facing highlights, copy-pasteable Quick Install commands (`install.sh`, `install.ps1`, `.whl`), the 7-artifact Release Assets table, and Requirements.
   - Never rely on raw `--generate-notes` commit dumps for formal releases.
4. **Run All Local Gates Before Pushing**:
   - `python scripts/bump-version.py --check vX.Y.Z`
   - `python scripts/extract-release-notes.py --tag vX.Y.Z --changelog CHANGELOG.md`
   - `PYTHONIOENCODING=cp1252 python scripts/extract-release-notes.py --tag vX.Y.Z --changelog CHANGELOG.md >/dev/null`
   - Validate `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `.github/workflows/macos-compat.yml`, and `.github/release.yml` YAML syntax when modified.
   - Run `python -m pytest -q` and `PYTHONIOENCODING=cp1252 python -m pytest -q tests/test_packaging_and_release.py`.
   - When UI or IDE extension files changed, also run `typecheck`, `test`, and `build` in `ui/` and `ide-extension/`.
5. **Preserve Pipeline Architecture**:
   - Keep Draft GitHub Release artifact passing in `.github/workflows/release.yml` (do not reintroduce `actions/upload-artifact` / `actions/download-artifact`).
   - Write extracted release notes to `dist/release-notes.md` (outside `dist/release/`).
6. **Re-Release Order (If Replacing an Existing Tag)**:
   - Delete the old GitHub Release **first** -> tidy/amend local commit & run local gates -> delete local & remote tag (`git tag -d vX.Y.Z && git push origin :refs/tags/vX.Y.Z`) -> push `main` (`--force-with-lease` if rewritten) -> push fresh `vX.Y.Z` tag -> verify both CI and Release workflows + rendered Release page.

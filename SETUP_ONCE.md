# Testing and publishing Nimly Access Manager

## Maintainer setup

Use GitHub-hosted runners for this public repository. No deployment key, home
network credentials or personal token is needed. The release job uses the
built-in `GITHUB_TOKEN` with `contents: write` on `main` only.

After the first successful check, protect `main` in **Settings → Branches**:
require a pull request, the `validate-nimly` status check from GitHub Actions,
and an up-to-date branch. Apply the rule to administrators too. Do not require
`release-nimly` on a PR: it only runs after merge.

## Preparing a change

Start a branch from current `main`. For a change under
`custom_components/nimly_access_manager`, choose a higher version and run:

```sh
python3 scripts/release.py bump 1.0.0b16
```

This updates the manifest, panel URL, displayed version and README together.
Use `X.Y.ZbN` for a beta or `X.Y.Z` for a stable release. A final version
sorts after its betas. Documentation and CI-only changes need no bump.

From the repository root, run:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
node --test tests/test_unlock_panel.cjs
python3 scripts/release.py build --base "$(git merge-base HEAD origin/main)"
```

For a normal branch or a fork, open a PR against `main` and merge it manually.
`validate-nimly` tests each branch push and the PR merge result. It checks
version consistency, builds a reproducible HACS ZIP without caches or bytecode,
then starts the ZIP in an isolated Home Assistant Core container and verifies
the served panel.

## Automatic pull requests for maintainers

To opt in, push a **new** branch such as `auto/panel-fix` to this repository.
The maintainer's external automation opens a PR against `main` and reuses it
on later pushes. It updates a conflict-free branch if `main` advances and
waits for `validate-nimly` to pass on the current PR revision and base before
merging. A green branch push alone is not enough.

Fix failed checks on the same branch. Drafts and conflicts wait for you.
Closing the PR stops automation for that branch; use a new name next time.
Use a branch outside `auto/` if you want to review before merging.
No write credential for this automation belongs in the public repository.

## After merge

The workflow tests the actual `main` commit again. `release-nimly` rebuilds
from a clean checkout, compares SHA-256 with the tested ZIP and verifies the
uploaded asset before publishing `vVERSION`. Beta versions are pre-releases.
A documentation-only change does not replace an existing release or move its
tag. The first run can publish the current version if it has no release yet.

If publication was interrupted, choose **Actions → Nimly Access Manager →
Run workflow → main**. A matching draft can be resumed. A moved branch, a
conflicting tag, or a different asset under the same version stops publication.
Investigate the conflict; do not overwrite a published version. To revert an
integration change, submit the previous code with a new, higher version.

# Alpha releases

Official releases include source on GitHub; candidates containing the MCP distribution
workflow also attach the tested NixOS x86_64 MCP closure (see [MCP_RELEASE.md](MCP_RELEASE.md)). `make release` and `make publish`
remain the separate client-distribution commands; they do not publish a GitHub release.
The current release is `v0.1.0-alpha.6`, the first release published from this public repository.
Earlier alphas were distributed privately and are not published here.
Readiness alone does not prove publication or a successful installation.

## Version contract

Use `v0.MINOR.PATCH-alpha.N` tags, with N starting at 1. Increment N for a new
candidate; never move a published tag or replace its source. Breaking changes are
allowed during alpha and must be called out in `docs/releases/<tag>.md`.

| Surface | Alpha.6 | Rule |
|---|---|---|
| Git tag, client manifest | `v0.1.0-alpha.6` | Canonical release identifier |
| Python projects, `uv.lock`, module `__version__`, health/OpenAPI/CLI | `0.1.0a6` | PEP 440 spelling of the same version |
| Rust manifest/lock | `0.1.0-alpha.6` | SemVer spelling of the same version |

Update all five Python project versions (workspace plus four packages), four
module versions, both Cargo files, `uv.lock` and `release.toml` together. Run
`uv lock --check`, `cargo metadata --locked --no-deps --format-version 1` in `tui/`,
and `python3 deploy/check_release.py`. No dependency upgrade is needed for a version bump.
The checker uses only Python 3.11+'s standard library and works without `.git`.

## Prepare and review

1. Read the open release gates and known limitations. Describe model-evidence limits
   and reassess known limitations for each candidate; a maintainer's acceptance of a
   known risk is not correctness evidence.
2. Check that the notes describe who can install the release and how. A maintainer's
   own successful download proves nothing about anyone else's installation.
3. Prepare notes: breaking changes/migrations, backups, supported architectures,
   install/MCP path, known limits and links to actual evidence. Replace resolved
   publication-gate text with evidence links, then set `publication_ready = true`
   in the same reviewed PR. Publication refuses a false flag or notes that still
   contain the candidate Publication gates heading.
4. Run local checks before pushing. CI runs Python, JS, Rust, Docker, Nix server,
   Nix Python tests and the NixOS VM. Normal CI cancels superseded runs on the
   same branch; release checks do not cancel in-progress publication. Avoid
   repeated pushes solely to poll status. Merge the reviewed candidate first.

## Publish an exact revision

From a clean checkout of the reviewed, merged commit (replace COMMIT below):

```sh
git fetch origin main --tags
git switch --detach COMMIT
python3 deploy/check_release.py --tag v0.1.0-alpha.6 --publish
git merge-base --is-ancestor HEAD origin/main
git tag -a v0.1.0-alpha.6 -m 'tally v0.1.0-alpha.6'
git push origin refs/tags/v0.1.0-alpha.6
```

Tag creation uses the maintainer's configured identity/signing policy. Never
retag an existing version. Pushing the tag triggers `alpha release`; the workflow
resolves the commit, checks it belongs to main and validates versions/readiness.
It reruns the reusable CI against that immutable SHA, compares the downloaded
GitHub tag archive with `git archive` of the commit, builds all four Python
wheels from the downloaded source, and smoke-tests the installed MCP entrypoint.
CI also exports the exact revision's Nix MCP runtime and installs it on a separate
fresh NixOS client against the matching real server. Only after both validations
does it create a **prerelease**, with `latest=false`, attaching the tested closure,
installer, metadata and checksums. GitHub's source archives contain the whole
tracked application. Alpha.1 predates MCP artifacts and is not retrofitted.

After publication a separate job downloads the release archive, compares its
contents again, builds the server and boots a fresh NixOS VM with disposable data.
The VM checks startup, unauthorized API refusal, authenticated API requests,
form login via a curl cookie jar and a book HTML page, persisted postings, restart and
firewall configuration. It does not contact bank providers or exercise physical
passkey hardware. A separate fresh client then installs the downloaded MCP assets and
verifies an authenticated read through a dedicated agent connection. Download the workflow's `published-source-verification-<tag>` evidence artifact
before its retention expires. Include the MCP evidence and release metadata.
Record the release URL, commit, workflow and downloaded verification evidence in
the candidate's publication-readiness PR. A green PR workflow alone is insufficient.

After publication, the first follow-up commit must reset `publication_ready = false`.
Start each next candidate with its own Publication gates section and resolve it
in review. Readiness applies to that candidate, not all future tags.

## Failure and retry

- Before publication: investigate the failed job. A transient failure can be
  retried from Actions, or with `gh workflow run release.yml -f tag=<tag>` after
  the workflow is on main. Retries use the existing tag, never a moving branch.
- A retry never edits an existing published prerelease. The workflow appends an
  exact commit marker to the release body at creation and requires that marker
  on retries, alongside re-fetching/dereferencing the tag. This does not depend
  on GitHub's `target_commitish` behavior for pre-existing tags. A pre-existing
  draft, non-prerelease or mismatched/missing commit marker fails closed. For
  releases with MCP assets, retries compare every published asset with the tested
  bundle and fail on missing/different bytes; they never overwrite or silently
  complete a partial asset upload. Use a new reviewed candidate after a partial
  publication failure. Do not manually
  create a draft for the workflow's tag.
- If code, packaging or notes need correction after tagging, make a reviewed
  change and use a new alpha number. Preserve the failed version's history.
- If post-publication verification fails, the release already exists. Record the failure in the
  candidate's publication-readiness PR,
  open a linked follow-up issue, promptly mark the release notes as failed verification with the run link,
  and advise recipients not to install it. Investigate before publishing the next
  alpha. Do not silently move the tag or report publication as installation proof.
- Source archives are checked by content against the exact Git tree. The saved
  SHA-256 identifies the particular downloaded archive; GitHub may regenerate
  archive compression, so compare extracted contents for long-term verification.
  If custom assets are added later, ship and verify their checksums separately.

## Clients and external dependencies

NixOS builds require Nix with flakes, network access to the locked public inputs,
Python wheels/source distributions and Nix caches/build sources. No private
runtime service or developer checkout is required. Live providers (SimpleFIN,
Strike, Bitcoin Core) are optional and need the operator's own access/configuration.
Ollama is only needed for local-model chat, not the server or MCP adapter.

Use the same pinned source for `tally-server` and `tally-agent` (see NIXOS.md).
`/var/lib/tally/dist` is mutable deployment state, not part of the server closure.
A server upgrade cannot refresh it. To serve clients, check out the release tag
and run `make publish VERSION=v0.1.0-alpha.6` from the appropriate client build
machine. The wheel reports `0.1.0a6`; the manifest records `v0.1.0-alpha.6`.
`make release` builds only the host's TUI target and currently replaces local
`dist/`. Do not imply a cross-platform binary matrix. NixOS MCP clients use the
[prebuilt closure](MCP_RELEASE.md); that guide records the Settings/dist refresh
procedure, actual platform scope, upgrades and authenticated-install check.

Workflow references: [GitHub reusable workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows),
[workflow syntax and permissions](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax).

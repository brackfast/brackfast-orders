# GitHub mirror

The repository's home is the self-hosted server (origin). GitHub has a read-only copy,
https://github.com/brackfast/brackfast-orders, so people can read the code before they run it, report bugs, star and
link it. Nothing is committed on GitHub; it only follows origin. As the Brackfast Gateway's (its MIRROR.md), with three
differences: the history starts at the source release, internal files stay out, and issues are on for bugs.

- `tools/push_github_mirror.py URL [--dry-run]`: pushes main and the release tags since the source release, rewritten
  (below); refuses a non-GitHub URL and a main that differs from origin/main. `--local DIR` writes the mirror's history
  into a new folder instead, to look at.
- `.github/workflows/close-prs.yml` closes pull requests with a pointer to issues; `.github/ISSUE_TEMPLATE/` has the bug
  report form (version, system, gateway, steps) and sends wishes and questions to the feedback form.
- README.md's first lines say it is a read-only mirror; CONTRIBUTING.md gives the rules; LICENSE.md is FSL-1.1-MIT.

## What the mirror shows

- **From the source release on:** the commit tagged `source-release` (annotated, on origin, not pushed) is the mirror's
  first commit, without parents; the history before it is not published (it holds the former live license and
  internal material). Release tags before it are left out.
- **Without internal files** in every commit: `marketing/`, `website/` (moved to `../company` on 2026-11-30), `CLAUDE.md`,
  `.claude/`, `TESTING.md`, `tools/paper_test.py`, `paper-reports/` (`EXCLUDE` in the script).
- **Without co-author trailers:** `Co-Authored-By:` lines leave the commit messages (GitHub lists a co-author as a
  contributor; origin keeps them).
- **Without personal names:** every author, committer and tagger becomes the GitHub account **brackfast-io** (its
  no-reply address, `IDENTITY`; since 2026-11-30, before `Brackfast Orders <noreply@brackfast.io>`);
  the authors' names, read from the history, are replaced in every file ("The Brackfast Orders authors", first name
  "NAME"). No name is written in the repository for this.

The rewrite gives the same commit ids on every push, so no push needs force, except after the source-release tag,
`EXCLUDE` or the identity changed (`--force`). Checked 2026-11-30 on a throwaway clone with a test tag: two commits
(the release and one after it), only the tag after it, the internal files gone, no name in identities.

## The first time

1. Commit, then tag the commit that is published first and push both:
   `git tag -a source-release -m "Source release"` and `git push origin main source-release`.
2. On GitHub, organisation `brackfast`: create the public repository `brackfast-orders` (empty: no README, no license).
   Issues on; Wiki, Projects and Discussions off. Description, website https://brackfast.io and topics as the gateway's.
3. Look first: `uv run --no-project tools/push_github_mirror.py --local ../orders-mirror-check`, then
   `uv run --no-project tools/push_github_mirror.py https://github.com/brackfast/brackfast-orders.git --dry-run`.
4. Push: the same without `--dry-run` (sign-in as in the gateway's MIRROR.md).

## Since 2026-12-18: a folder of the monorepo

On the self-hosted server this folder is now part of one repository with the other Brackfast programs. The script
takes the folder's history out of it with `git subtree split` (the same commits as before, so the mirror goes on
without a force push) and its tags from `refs/tags/<folder>/*`; nothing of the other folders reaches GitHub. The root's
`tools/push_mirrors.py` pushes both mirrors, the Brackfast Gateway's and Brackfast Orders'.

## Updating the mirror

After pushing to origin (every release, or whenever GitHub should catch up):

```
uv run --no-project tools/push_github_mirror.py https://github.com/brackfast/brackfast-orders.git
```

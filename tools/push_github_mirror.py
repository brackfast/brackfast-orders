"""Push Brackfast Orders to its read-only GitHub mirror: main from the source release on, and the release tags since.

	uv run --no-project tools/push_github_mirror.py https://github.com/brackfast/brackfast-orders.git --dry-run
	uv run --no-project tools/push_github_mirror.py https://github.com/brackfast/brackfast-orders.git
	uv run --no-project tools/push_github_mirror.py --local DIR      # the mirror's history into DIR, to look at

origin (the self-hosted server) stays the real repository; the mirror only follows it (MIRROR.md). The script refuses
a URL that is not GitHub, and a main that differs from origin/main (push to origin first).

On a temporary bare clone (origin's history is never touched), with git filter-repo (through uvx):

- **History from the source release on:** the commit tagged `BASE_TAG` becomes the first commit (no parents: a
  graft made permanent); what came before it is not published. Tags older than it are left out.
- **Internal files left out** in every commit: `EXCLUDE` (marketing, internal notes, the paper test).
- **No co-author trailers:** "Co-Authored-By:" lines leave the commit messages (GitHub would list a co-author as the
  repository's contributor).
- **No personal name:** every author, committer and tagger becomes `IDENTITY`; the authors' names, read from the
  history (none is written here), are replaced in every file (full name -> `AUTHORS`, first name -> `FIRST_NAME`).

filter-repo gives the same commit ids for the same input, so a later push needs no force.

	--force   replace the mirror's history (after BASE_TAG, EXCLUDE, IDENTITY or AUTHORS changed)
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MONOREPO = ROOT.parent                         # since 2026-12-18 this folder is part of the monorepo brackfast
PREFIX = ROOT.name                             # the folder in it; its tags there are refs/tags/<PREFIX>/<tag>
GITHUB_URL = re.compile(r"^(git@github\.com:|https://github\.com/)[\w.-]+/[\w.-]+?(\.git)?$")
BASE_TAG = "source-release"                 # the first published commit (annotated tag on origin, not pushed)
RELEASE_TAG = re.compile(r"^v\d+\.\d+\.\d+")
EXCLUDE = ["marketing/", "website/", "CLAUDE.md", ".claude/", "TESTING.md", "tools/paper_test.py", "paper-reports/"]
IDENTITY = "Brackfast <363213632+brackfast-io@users.noreply.github.com>"     # the GitHub account brackfast-io (its no-reply address): its commits; until 2026-11-30 "Brackfast Orders <noreply@brackfast.io>"
# commit messages without their co-author trailers (origin keeps them): GitHub lists a co-author as a contributor
STRIP_TRAILERS = (
	"lines = [l for l in message.split(b'\\n') if not l.lower().startswith(b'co-authored-by:')]\n"
	"return b'\\n'.join(lines).rstrip() + b'\\n'"
)
AUTHORS = "The Brackfast Orders authors"
FIRST_NAME = "NAME"
UMLAUTS = [{"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"},
	{"ä": "a", "ö": "o", "ü": "u", "Ä": "A", "Ö": "O", "Ü": "U", "ß": "ss"}]


def git(*args: str, cwd: Path = ROOT, capture: bool = True) -> str:
	result = subprocess.run(["git", *args], cwd=cwd, text=True, check=True, encoding="utf-8",
		stdout=subprocess.PIPE if capture else None)
	return (result.stdout or "").strip()


def check_main() -> None:
	"""Local main = origin/main, after a fetch: the mirror gets exactly what the server has."""
	git("fetch", "--quiet", "--tags", "origin")
	main, upstream = git("rev-parse", "main"), git("rev-parse", "origin/main")
	if main != upstream:
		sys.exit(f"main ({main[:9]}) differs from origin/main ({upstream[:9]}): push or pull first.")


def people(repo: Path) -> tuple[set[str], set[str]]:
	"""Every name and email of the commits' authors and committers and of the tags' taggers."""
	names = set(git("log", "--all", "--format=%an%n%cn", cwd=repo).splitlines())
	emails = set(git("log", "--all", "--format=%ae%n%ce", cwd=repo).split())
	for line in git("for-each-ref", "refs/tags", "--format=%(taggername)\t%(taggeremail)", cwd=repo).splitlines():
		name, _, email = line.partition("\t")
		names.add(name)
		emails.add(email.strip("<>"))
	return {n.strip() for n in names} - {""}, emails - {""}


def replacements(names: set[str]) -> list[str]:
	"""filter-repo expressions: full names (as written and without umlauts) first, then the first names."""
	full = {spelling for name in names if " " in name
		for spelling in [name, *(name.translate(str.maketrans(table)) for table in UMLAUTS)]}
	first = {name.split()[0] for name in names if " " in name}
	lines = [f"{n}==>{AUTHORS}" for n in sorted(full, key=len, reverse=True)]
	return lines + [f"regex:\\b{re.escape(n)}\\b==>{FIRST_NAME}" for n in sorted(first)]


def split_clone(clone: Path) -> None:
	"""A bare repository at clone with this folder's history alone, as it was before the monorepo: main from
	`git subtree split` (the same commit ids as the old repository had), the tags from refs/tags/<PREFIX>/*.
	Nothing of the monorepo's other folders gets into it."""
	git("init", "--quiet", "--bare", str(clone), cwd=MONOREPO)
	split = git("subtree", "split", "--quiet", f"--prefix={PREFIX}", "main", cwd=MONOREPO)
	git("push", "--quiet", str(clone), f"{split}:refs/heads/main", f"refs/tags/{PREFIX}/*:refs/tags/*", cwd=MONOREPO)
	files = git("ls-tree", "-r", "--name-only", "main", cwd=clone).splitlines()
	if any(f.startswith(("charts/", "company/", "gateway/", "orders/")) for f in files):
		sys.exit("the split holds another folder of the monorepo: not pushed")


def rewritten_clone(work: Path) -> Path:
	"""A bare clone of ROOT as the mirror shows it; ROOT and origin stay as they are."""
	clone = work / "mirror.git"
	split_clone(clone)
	try:
		base = git("rev-parse", f"{BASE_TAG}^{{commit}}", cwd=clone)
	except subprocess.CalledProcessError:
		sys.exit(f"no tag {BASE_TAG!r}: tag the source release first (MIRROR.md)")
	for line in git("for-each-ref", "refs/tags", "refs/heads", "--format=%(refname)", cwd=clone).splitlines():
		keep = line == "refs/heads/main" or (line.startswith("refs/tags/") and RELEASE_TAG.match(line[10:])
			and subprocess.run(["git", "merge-base", "--is-ancestor", base, line], cwd=clone).returncode == 0)
		if not keep:
			git("update-ref", "-d", line, cwd=clone)        # other branches, BASE_TAG itself, releases before it
	names, emails = people(clone)
	git("replace", "--graft", base, cwd=clone)            # the first published commit: no parents
	mailmap, expressions, paths = work / "mailmap", work / "replace.txt", work / "paths.txt"
	mailmap.write_text("".join(f"{IDENTITY} <{e}>\n" for e in sorted(emails)), encoding="utf-8")
	expressions.write_text("\n".join(replacements(names)) + "\n", encoding="utf-8")
	paths.write_text("".join(f"{p}\n" for p in EXCLUDE), encoding="utf-8")
	subprocess.run(["uvx", "git-filter-repo", "--force", "--mailmap", str(mailmap), "--replace-text", str(expressions),
		"--paths-from-file", str(paths), "--invert-paths", "--message-callback", STRIP_TRAILERS], cwd=clone, check=True)
	for ref in git("for-each-ref", "refs/replace", "--format=%(refname)", cwd=clone).splitlines():
		git("update-ref", "-d", ref, cwd=clone)
	left = [n for n in people(clone)[0] if n != IDENTITY.split(" <")[0]]
	if left:
		sys.exit(f"names left in the rewritten history: {left}")
	if "co-authored-by:" in git("log", "--all", "--format=%B", cwd=clone).lower():
		sys.exit("co-author trailers left in the rewritten history")
	roots = git("rev-list", "--max-parents=0", "main", cwd=clone).split()
	if len(roots) != 1:
		sys.exit(f"the rewritten history has {len(roots)} first commits, not 1")
	return clone


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("url", nargs="?", help="the GitHub repository, https://github.com/OWNER/NAME(.git)")
	parser.add_argument("--dry-run", action="store_true", help="show what would be pushed, push nothing")
	parser.add_argument("--local", type=Path, help="clone the mirror's history into this new folder instead of pushing")
	parser.add_argument("--force", action="store_true", help="replace the mirror's history")
	args = parser.parse_args()
	if args.local:
		if args.url or args.local.exists():
			sys.exit("--local DIR: a new folder, and no URL")
	elif not args.url or not GITHUB_URL.match(args.url):
		sys.exit(f"not a GitHub repository URL: {args.url!r}")
	if not args.local:
		check_main()
	with tempfile.TemporaryDirectory(prefix="brackfast-orders-mirror-") as tmp:
		source = rewritten_clone(Path(tmp))
		if args.local:
			git("clone", "--quiet", "--no-local", str(source), str(args.local.resolve()), cwd=Path(tmp))
			print(f"the mirror's history: {args.local}")
			return
		push = ["push", "--porcelain", *(["--dry-run"] if args.dry_run else []), *(["--force"] if args.force else []),
			args.url, "refs/heads/main:refs/heads/main", "refs/tags/*:refs/tags/*"]
		print("git", " ".join(push), f"(from {source})")
		git(*push, cwd=source, capture=False)


if __name__ == "__main__":
	main()

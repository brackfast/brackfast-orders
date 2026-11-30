"""Build Brackfast Orders as a program for this system: the executable in a folder, packed to pass on.

	uv run --no-project tools/build_exe.py           # -> dist/brackfast-orders-<version>-<date>-<system>.zip / .tar.xz
	uv run --no-project tools/build_exe.py --dir     # a folder instead of the archive (to test)
	uv run --no-project tools/build_exe.py --beta    # the beta: paper accounts only -> dist/brackfast-orders-beta-<version>-...
	uv run --no-project tools/build_exe.py --bridge  # also as brackfast[-beta]-...: the first release after the rename

As pardus's tools/bundle.py --exe: Nuitka (pinned) compiles a standalone folder with the executable,
Python, the packages and our modules (brackfast_orders, brackfast_gateway's protocol, ibkrio) as machine code: no .py
files, nothing to install or download on the other PC. Nuitka does not cross-compile: a Linux build is
made on Linux (it runs on Linux systems with the build system's glibc or newer, so build on an older one).

Windows: needs Visual Studio with C++ -> brackfast-orders.exe in a zip. No console window: output and a crash's
traceback before the window go to brackfast-orders.out.txt / .err.txt next to the exe.
Linux: needs gcc, patchelf and the Python headers (uv's Python has them) -> brackfast-orders in a .tar.xz
(keeps the executable bit); output goes to the terminal it is started from.
README.txt in the archive is USER-README.md. A release (a plain X.Y.Z version from the tag) also gets
dist/brackfast-orders-<version>-changes.md: that version's section of CHANGELOG.md, for the website; the build stops
if CHANGELOG.md has none. A development build (0.1.1.dev3+g...) gets one from CHANGELOG.md's "## Next" (the changes
since the last release), if there is one.
A beta (--beta) has brackfast_orders/_edition.py (BETA = True) compiled in, written for the build and removed after it
(brackfast_orders/edition.py): it refuses live accounts and can not be started otherwise. Its archive and folder are named
brackfast-orders-beta, its README says it, and its changes file is brackfast-orders-beta-<version>-changes.md
("Brackfast Orders Beta").
--bridge (the first release after the rename from Brackfast to Brackfast Orders, 2026-11): the archive also as
brackfast[-beta]-<version>-..., with the executable named brackfast(.exe): the Brackfasts out there look for that
name in index.json, and their updater expects <top>/brackfast.exe and starts it; the Download page lists it once.
The first build takes a while (dist/build-<system> keeps the build folder, later builds are quicker).
On Linux the packages go into .venv-<system>: the same folder can be built from Windows and WSL.
"""
from __future__ import annotations

import argparse
import datetime
import io
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUITKA = "nuitka==4.3.1"
LAUNCHER = ROOT / "tools" / "run_brackfast_orders.py"
NAME = "brackfast-orders"                          # the project, archive, folder and executable
PACKAGE = "brackfast_orders"
OLD_NAME = "brackfast"                             # up to 2026-11 (Brackfast): --bridge
WINDOWS = sys.platform == "win32"
SYSTEM = "windows" if WINDOWS else f"{sys.platform}-{platform.machine().lower()}"     # windows | linux-x86_64 ...
PROGRAM = NAME + (".exe" if WINDOWS else "")
OLD_PROGRAM = OLD_NAME + (".exe" if WINDOWS else "")
# package data Nuitka does not find by itself: imgui_bundle's (fonts, the GLFW library), tzdata's (New York time)
PACKAGE_DATA = ["imgui_bundle", "tzdata"]
GLFW = "glfw3.dll" if WINDOWS else "libglfw.so.3"   # the title bar's minimize calls it (titlebar._glfw)
OWN = {PACKAGE, "brackfast_gateway", "ibkrio"}     # compiled, never as source in the build
DEMOS = ("imgui_bundle/demos_assets/", "imgui_bundle/demos_cpp/", "imgui_bundle/demos_python/")
EDITION = ROOT / PACKAGE / "_edition.py"               # the beta's flag (brackfast_orders/edition.py), only during a beta build
BETA = False                                        # --beta
BRIDGE = False                                      # --bridge

_version: str | None = None


def version() -> str:
	"""Brackfast Orders' version from git: the latest tag vX.Y.Z, X.Y.(Z+1).devN+g<commit> for commits after it (and
	.d<date> with uncommitted changes). Reinstalling Brackfast in the build's environment rewrites
	brackfast_orders/_version.py from git (hatch-vcs, pyproject.toml), the module the program shows its version from."""
	global _version
	if _version is None:
		if subprocess.run(["uv", "sync", "--frozen", "--project", str(ROOT), "--reinstall-package", NAME],
				env=uv_env(), stdout=subprocess.DEVNULL).returncode:
			sys.exit("uv sync failed")
		text = (ROOT / PACKAGE / "_version.py").read_text(encoding="utf-8")
		_version = re.search(r"^__version__ = version = '([^']+)'", text, re.M).group(1)
		if not is_release(_version):
			print(f"warning: {_version} is not a release: tag the commit (git tag -a vX.Y.Z) and commit all changes")
		if "brackfast.example" in (ROOT / PACKAGE / "updates.py").read_text(encoding="utf-8"):
			print("warning: updates.INDEX_URL / DOWNLOAD_PAGE are placeholders: this build's update check reaches nothing")
	return _version


def is_release(v: str) -> bool:
	return re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", v) is not None


def readme(v: str) -> str:
	"""README.txt in the archive: USER-README.md (for users) under a title with the version (and the beta's note)."""
	title = f"{program_name()} {v}"
	note = ("This is a beta of Brackfast Orders. It works with paper accounts only: connected to a live account, it\n"
		"shows nothing of it and sends no orders.\n\n\n" if BETA else "")
	return f"{title}\n{'=' * len(title)}\n\n{note}" + (ROOT / "USER-README.md").read_text(encoding="utf-8")


def changes(v: str) -> str:
	"""CHANGELOG.md's section of version v (without its heading), as the website lists it."""
	text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
	m = re.search(rf"^## {re.escape(v)}[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
	if m is None or not m.group(1).strip():
		sys.exit(f"CHANGELOG.md has no section '## {v}': describe this version's changes there first")
	return f"# {program_name()} {v}\n\n{m.group(1).strip()}\n"


def dev_changes(v: str) -> str | None:
	"""A development build's notes: CHANGELOG.md's "## Next", the changes since the last release (None: no such section)."""
	text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
	m = re.search(r"^## Next[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
	if m is None or not m.group(1).strip():
		return None
	last = re.search(r"^## (\d+\.\d+\.\d+\S*)", text, re.M)
	since = f" since {last.group(1)}" if last else ""
	return f"# {program_name()} {v}\n\nA development build: the changes{since}.\n\n{m.group(1).strip()}\n"


def program_name() -> str:
	"""The program's name in the release notes: the beta's or the full program's."""
	return "Brackfast Orders Beta" if BETA else "Brackfast Orders"


def uv_env() -> dict[str, str]:
	"""Off Windows the project's packages go into .venv-<system>: a folder shared with Windows (WSL's /mnt/c)
	keeps its .venv, which uv would otherwise replace."""
	env = dict(os.environ)
	if not WINDOWS:
		env.setdefault("UV_PROJECT_ENVIRONMENT", str(ROOT / f".venv-{SYSTEM}"))
	return env


def system_flags() -> list[str]:
	if WINDOWS:
		# Windows' file version is numbers only: 0.2.0b1 -> 0.2.0
		numeric = re.match(r"\d+(\.\d+){0,3}", version()).group(0)
		return ["--msvc=latest", "--windows-console-mode=disable",
			"--force-stdout-spec={PROGRAM_BASE}.out.txt", "--force-stderr-spec={PROGRAM_BASE}.err.txt",
			f"--product-name={program_name()}", f"--product-version={numeric}", f"--file-version={numeric}",
			f"--windows-icon-from-ico={ROOT / 'assets' / 'brackfast.ico'}"]          # tools/make_icon.py
	missing = [tool for tool in ("gcc", "patchelf") if not shutil.which(tool)]
	if missing:
		sys.exit(f"{' and '.join(missing)} not found on PATH (Debian / Ubuntu: apt install gcc patchelf)")
	# Nuitka takes libglfw.so.3 as a library itself; as package data too it refuses the build (a conflict)
	return ["--noinclude-data-files=imgui_bundle/libglfw.so*"]


def build(out: Path, as_dir: bool) -> Path:
	if not shutil.which("uv"):
		sys.exit("uv not found on PATH")
	if not (ROOT / "uv.lock").is_file():
		sys.exit("uv.lock missing: run uv lock")
	build_dir = out / f"build-{SYSTEM}"
	cmd = ["uv", "run", "--frozen", "--project", str(ROOT), "--with", NUITKA,
		"python", "-m", "nuitka", "--standalone", "--assume-yes-for-downloads",
		f"--output-dir={build_dir}", f"--output-filename={PROGRAM}",
		*system_flags(),
		*(f"--include-package-data={p}" for p in PACKAGE_DATA),
		LAUNCHER.name]
	print(f"compiling {program_name()} {version()} for {SYSTEM} with {NUITKA} (takes a while; "
		f"log: {build_dir}.log)")
	build_dir.parent.mkdir(parents=True, exist_ok=True)
	try:
		if BETA:
			EDITION.write_text("BETA = True                 # written by tools/build_exe.py --beta for the build\n",
				encoding="utf-8")
		else:
			EDITION.unlink(missing_ok=True)      # a beta build's, left by an aborted one
		with open(f"{build_dir}.log", "w", encoding="utf-8") as log:
			if subprocess.run(cmd, cwd=LAUNCHER.parent, env=uv_env(), stdout=log, stderr=subprocess.STDOUT).returncode:
				sys.exit(f"nuitka failed, see {build_dir}.log")
	finally:
		EDITION.unlink(missing_ok=True)          # the sources stay the full program
	dist = build_dir / f"{LAUNCHER.stem}.dist"
	# no strip on Linux: it would save ~5 MB, but breaks the libraries Nuitka has patched with patchelf
	# (_imgui_bundle.so: "ELF load command address/offset not page-aligned")
	files: dict[str, bytes | Path] = {p.relative_to(dist).as_posix(): p for p in dist.rglob("*") if p.is_file()}
	# imgui_bundle's demos (its package data, ~4 MB): Brackfast Orders uses none of them
	files = {rel: p for rel, p in files.items() if not rel.startswith(DEMOS)}
	sources = [rel for rel in files if rel.split("/")[0] in OWN and rel.endswith((".py", ".pyc"))]
	if sources:
		sys.exit(f"sources in the build ({', '.join(sources[:5])}): Brackfast Orders is distributed without them")
	if f"imgui_bundle/{GLFW}" not in files:
		print(f"warning: imgui_bundle/{GLFW} is not in the build: the title bar's minimize will not work")
	# the libraries' license texts (the About dialog shows them; the program has no package metadata to make them)
	licenses = subprocess.run(["uv", "run", "--frozen", "--project", str(ROOT), "python", "-m", f"{PACKAGE}.about",
		*(["--beta"] if BETA else [])], cwd=ROOT, env=uv_env(), capture_output=True, check=True).stdout.decode("utf-8")
	licenses = licenses.replace("\r\n", "\n")          # stdout on Windows has \r\n already: once, not \r\r\n
	files["THIRD-PARTY-LICENSES.txt"] = (licenses.replace("\n", "\r\n") if WINDOWS else licenses).encode("utf-8")
	text = readme(version())
	files["README.txt"] = (text.replace("\n", "\r\n") if WINDOWS else text).encode()
	top = f"{NAME}-beta" if BETA else NAME           # unpacked next to the full program, not over it
	target = write(files, out, top, f"{top}-{version()}-{datetime.date.today():%Y%m%d}-{SYSTEM}", as_dir)
	if BRIDGE and not as_dir:
		# the Brackfasts' updater: an archive named brackfast[-beta]-..., <top>/brackfast(.exe) in it, started by that name
		old = {(OLD_PROGRAM if rel == PROGRAM else rel): content for rel, content in files.items()}
		old_top = f"{OLD_NAME}-beta" if BETA else OLD_NAME
		bridge = write(old, out, old_top, f"{old_top}-{version()}-{datetime.date.today():%Y%m%d}-{SYSTEM}", False)
		print(f"{bridge} (the same, for the Brackfasts' update: {OLD_PROGRAM})")
	return target


def write(files: dict[str, bytes | Path], out: Path, top: str, archive: str, as_dir: bool) -> Path:
	"""files (path in the bundle -> content or source file) as the folder out/top-<system>, or as out/archive
	(.zip on Windows, else .tar.xz, which keeps the executable bit) with top inside."""
	out.mkdir(parents=True, exist_ok=True)
	if as_dir:
		target = out / f"{top}-{SYSTEM}"
		if target.exists():
			shutil.rmtree(target)
		for rel, content in files.items():
			dest = target / rel
			dest.parent.mkdir(parents=True, exist_ok=True)
			if isinstance(content, Path):
				shutil.copy2(content, dest)
			else:
				dest.write_bytes(content)
		return target
	if WINDOWS:
		target = out / f"{archive}.zip"
		with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
			for rel, content in sorted(files.items()):
				if isinstance(content, Path):
					zf.write(content, f"{top}/{rel}")
				else:
					zf.writestr(f"{top}/{rel}", content)
		return target
	target = out / f"{archive}.tar.xz"
	with tarfile.open(target, "w:xz", preset=6) as tf:        # a third smaller than .tar.gz
		for rel, content in sorted(files.items()):
			if isinstance(content, Path):
				info = tf.gettarinfo(content, f"{top}/{rel}")
				if rel in (PROGRAM, OLD_PROGRAM):
					info.mode |= 0o755
				with open(content, "rb") as f:
					tf.addfile(info, f)
			else:
				info = tarfile.TarInfo(f"{top}/{rel}")
				info.size, info.mode, info.mtime = len(content), 0o644, int(datetime.datetime.now().timestamp())
				tf.addfile(info, io.BytesIO(content))
	return target


def main() -> None:
	parser = argparse.ArgumentParser(description="Build the Brackfast Orders program (Nuitka) and pack it")
	parser.add_argument("--out", default=str(ROOT / "dist"), help="output folder (default: dist)")
	parser.add_argument("--dir", action="store_true", help="write a folder instead of the archive")
	parser.add_argument("--beta", action="store_true", help="the beta: paper accounts only")
	parser.add_argument("--bridge", action="store_true", help="also as brackfast[-beta]-... with brackfast(.exe): the first "
		"release after the rename (the Brackfasts' updater finds and starts it)")
	args = parser.parse_args()
	global BETA, BRIDGE
	BETA, BRIDGE = args.beta, args.bridge
	out = Path(args.out).resolve()
	v = version()
	# before building: a release without its changes stops here; a development build takes "## Next"
	notes = changes(v) if is_release(v) else dev_changes(v)
	target = build(out, args.dir)
	size = target.stat().st_size if target.is_file() else sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
	print(f"{target} ({size / 1e6:.1f} MB)")
	if notes is None:
		print(f"no changes file: {v} is not a release, and CHANGELOG.md has no ## Next")
	elif not args.dir:
		for name in (NAME, OLD_NAME) if args.bridge else (NAME,):
			path = out / f"{name}{'-beta' if BETA else ''}-{v}-changes.md"      # named as the archive: the site pairs them
			path.write_text(notes, encoding="utf-8", newline="\n")
			print(f"{path} (CHANGELOG.md's {v if is_release(v) else 'Next'})")


if __name__ == "__main__":
	main()

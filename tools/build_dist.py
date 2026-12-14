"""Build Brackfast Orders as a folder that runs with one click, for Windows and Linux: the source with its own Python.

	uv run --no-project tools/build_dist.py               # both systems
	uv run --no-project tools/build_dist.py --windows     # one of them (--linux)
	uv run --no-project tools/build_dist.py --dir         # Windows as a folder (dist/brackfast-orders[-beta]), to try it
	uv run --no-project tools/build_dist.py --beta        # the beta's name and update channel (brackfast-orders-beta-...)

-> dist/brackfast-orders[-beta]-<version>-<date>-windows.zip and ...-linux-x86_64.tar.xz, each with one folder
brackfast-orders[-beta]/:

	brackfast-orders.cmd / brackfast-orders     the launcher (double-click)
	brackfast-gateway.cmd / brackfast-gateway   the Brackfast Gateway on its own (Orders starts it when none runs)
	brackfast_orders/                           Brackfast Orders, as Python source: what is in the repository (FSL)
	brackfast_gateway/                          the Brackfast Gateway, as Python source, from ../brackfast-gateway
	                                            (MIT: brackfast_gateway/LICENSE; its guide brackfast_gateway/README.txt),
	                                            Interactive Brokers' client brackfast_gateway/ibkrio/ in it
	python/                                     a standalone Python (python-build-standalone, as uv's) with the
	                                            dependencies in its site-packages (versions from uv.lock; the
	                                            gateway's are Orders' too)
	LICENSE.md, LICENSES.txt, README.txt        Orders' license; which part is under which license; USER-README.md
	THIRD-PARTY-LICENSES.txt                    the notices and license texts of what it ships with (about.py)

No compiled program (until 2026-11-30 a Nuitka build, tools/build_exe.py): what runs is the code on GitHub. Both
archives are built on any system: the Python comes from its release archive (checked against its SHA-256), the wheels
through uv for the target platform (``uv pip install --python-platform``), as the Brackfast Gateway's tools/build_dist.py.

Two files exist only in the archive: brackfast_orders/_package.py (``updates.built()``: "Update and restart" works in
the package, not from the sources) and, for --beta, brackfast_orders/_edition.py (``edition.BETA``: the name "Brackfast
Orders Beta" and the brackfast-orders-beta-... updates). Every build is paper only (edition.py).

A release (a plain X.Y.Z version from the tag) also gets dist/brackfast-orders[-beta]-<version>-changes.md: that
version's section of CHANGELOG.md, for the website. The build stops if CHANGELOG.md has none. A development build
(0.1.1.dev8+g...) gets one from CHANGELOG.md's "## Next", if there is one.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATEWAY = ROOT.parent / "brackfast-gateway"              # the editable dependency: shipped whole, next to Orders
CACHE = ROOT / "build" / "cache"
NAME = "brackfast-orders"
OWN = ("brackfast_orders",)                              # our package, as source (ibkrio: the gateway's since 2026-12-07)
PYTHON = "3.13"
PBS = "https://github.com/astral-sh/python-build-standalone/releases/download/20260203/"
TARGETS = {
	"windows": {
		"python": PBS + "cpython-3.13.12%2B20260203-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
		"sha256": "95065b15468cc977a9000256b99e7408a6a9cb35ad2711873ba7b621ee37df19",
		"platform": "x86_64-pc-windows-msvc",
		"site_packages": "python/Lib/site-packages",
		"archive": "windows.zip",                         # updates.SYSTEM: "windows"
	},
	"linux": {
		"python": PBS + "cpython-3.13.12%2B20260203-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
		"sha256": "7f1340417839331260dd8ecc309a4f0d2acac1123f3fb7f76600cf52a53a4ef6",
		"platform": "x86_64-manylinux_2_28",           # glibc 2.28 or newer (Debian 10, Ubuntu 20.04, RHEL 8)
		"site_packages": f"python/lib/python{PYTHON}/site-packages",
		"archive": "linux-x86_64.tar.xz",               # updates.SYSTEM: "linux-x86_64"
	},
}
# Parts of the Python not needed (the window is imgui, not tkinter), and imgui_bundle's demos (~4 MB)
SKIP_PYTHON = ("idlelib/", "tkinter/", "turtledemo/", "ensurepip/", "test/", "site-packages/pip", "tcl/",
	"lib/tcl", "lib/tk", "lib/itcl", "lib/thread", "Tools/", "bin/idle", "bin/pip", "Scripts/")
SKIP_PACKAGES = ("imgui_bundle/demos_cpp/", "imgui_bundle/demos_python/", "imgui_bundle/demos_assets/",
	"imgui_bundle/python_backends/examples")         # examples, deep paths: Windows' 260 characters on update
DOCS = ("LICENSE.md",)

WINDOWS_LAUNCHER = """@echo off
rem Starts Brackfast Orders with the Python in this folder; pythonw: no console window stays open.
cd /d "%~dp0"
start "" "%~dp0python\\pythonw.exe" -E -s -m brackfast_orders %*
"""
GATEWAY_WINDOWS_LAUNCHER = """@echo off
rem Starts the Brackfast Gateway with the Python in this folder (Brackfast Orders starts it by itself when none runs).
cd /d "%~dp0"
start "" "%~dp0python\\pythonw.exe" -E -s -m brackfast_gateway %*
"""
GATEWAY_LINUX_LAUNCHER = """#!/bin/sh
# Starts the Brackfast Gateway with the Python in this folder (Brackfast Orders starts it by itself when none runs).
cd "$(dirname "$(readlink -f "$0")")" || exit 1
exec ./python/bin/python3 -E -s -m brackfast_gateway "$@"
"""
LICENSES = """Which part of this folder is under which license
================================================

brackfast_orders/     Brackfast Orders: Functional Source License, Version 1.1, MIT Future License
                      (FSL-1.1-MIT): LICENSE.md. Source available, not open source; each version
                      becomes MIT two years after its release.
brackfast_gateway/    The Brackfast Gateway, with brackfast_gateway/ibkrio/ (its Interactive Brokers
                      client): MIT License, brackfast_gateway/LICENSE.
python/               Python and the libraries both use: each under its own license, their notices
                      and license texts in THIRD-PARTY-LICENSES.txt.
"""
LINUX_LAUNCHER = """#!/bin/sh
# Starts Brackfast Orders with the Python in this folder.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
exec ./python/bin/python3 -E -s -m brackfast_orders "$@"
"""
BETA = False                                             # --beta
_version: str | None = None


def top() -> str:
	"""The archive's folder and the start of its name: the beta unpacks next to the full program, not over it."""
	return f"{NAME}-beta" if BETA else NAME


def program_name() -> str:
	return "Brackfast Orders Beta" if BETA else "Brackfast Orders"


def version() -> str:
	"""Brackfast Orders' version from git: the latest tag vX.Y.Z, X.Y.(Z+1).devN+g<commit> for commits after it (and
	.d<date> with uncommitted changes). Reinstalling brackfast-orders rewrites brackfast_orders/_version.py from git
	(hatch-vcs); the build ships that file with the source."""
	global _version
	if _version is None:
		if subprocess.run(["uv", "sync", "--frozen", "--inexact", "--project", str(ROOT), "--reinstall-package", NAME],
				stdout=subprocess.DEVNULL).returncode:
			sys.exit("uv sync failed (a running Brackfast Orders from .venv? close it)")
		text = (ROOT / "brackfast_orders" / "_version.py").read_text(encoding="utf-8")
		_version = re.search(r"^__version__ = version = '([^']+)'", text, re.M).group(1)
		if not is_release(_version):
			print(f"warning: {_version} is not a release: tag the commit (git tag -a vX.Y.Z) and commit all changes")
	return _version


def is_release(v: str) -> bool:
	return re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", v) is not None


def readme(v: str) -> str:
	"""README.txt in the archive: USER-README.md under a title with the version (and the beta's note)."""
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


def download(url: str, sha256: str) -> Path:
	"""The file at ``url``, kept in build/cache; checked against ``sha256`` (printed when the pin is empty)."""
	CACHE.mkdir(parents=True, exist_ok=True)
	path = CACHE / url.rsplit("/", 1)[1].replace("%2B", "+")
	if not path.exists():
		print(f"downloading {url}")
		tmp = path.with_suffix(".part")
		with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
			shutil.copyfileobj(r, f)
		tmp.replace(path)
	digest = hashlib.sha256(path.read_bytes()).hexdigest()
	if not sha256:
		print(f"  sha256 {digest} (not pinned: put it into TARGETS)")
	elif digest != sha256:
		sys.exit(f"{path.name}: sha256 {digest}, expected {sha256}")
	return path


def install_packages(target: dict, out: Path) -> None:
	"""The locked dependencies (uv.lock) for the target platform into ``out``: wheels only. The Brackfast Gateway (an
	editable path dependency) is left out of them: its source is copied instead (``gateway_files``)."""
	req = out.parent / "requirements.txt"
	subprocess.run(["uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project", "-o", str(req)],
		cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
	lines = [line for line in req.read_text(encoding="utf-8").splitlines() if "brackfast-gateway" not in line]
	req.write_text("\n".join(lines) + "\n", encoding="utf-8")
	# --python: a plain CPython of that version. Without it uv takes its default interpreter's ABI, and where that is
	# a free-threaded one (3.14t) it asks for cp313t wheels: imgui-bundle has none (the build stopped), numpy has
	# (wheels that the bundled 3.13 cannot load). Found in Charts' Linux test, 2026-12-14.
	subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(out), "--python", f"cpython-{PYTHON}",
		"--python-platform", target["platform"], "--python-version", PYTHON, "--only-binary", ":all:", "--no-deps",
		"-r", str(req)], cwd=ROOT, check=True)
	shutil.rmtree(out / "bin", ignore_errors=True)               # console scripts with this machine's paths


def gateway_files() -> dict[str, bytes]:
	"""The Brackfast Gateway beside Orders: its package as source (Orders imports the protocol, the symbol search and
	autostart from it, and starts it as ``-m brackfast_gateway``), its license and its users' guide. In the app's
	folder it finds config.cfg in %APPDATA%/brackfastgw (gateway.app.inside_app)."""
	pkg = GATEWAY / "brackfast_gateway"
	if not (pkg / "_version.py").is_file():
		sys.exit(f"{pkg}: _version.py missing (run uv sync there)")
	files = {}
	for p in sorted(pkg.rglob("*")):
		if p.is_file() and "__pycache__" not in p.parts:
			files[f"brackfast_gateway/{p.relative_to(pkg).as_posix()}"] = p.read_bytes()
	files["brackfast_gateway/LICENSE"] = (GATEWAY / "LICENSE").read_bytes()
	files["brackfast_gateway/README.txt"] = (GATEWAY / "USER-README.md").read_bytes()
	return files


class Writer:
	"""Files into the archive (or folder), all under top()/."""

	def __init__(self, path: Path) -> None:
		self.path = path

	def file(self, name: str, data: bytes, mode: int = 0o644) -> None: ...
	def link(self, name: str, target: str) -> None: ...
	def close(self) -> None: ...

	def tree(self, src: Path, dest: str, skip: tuple[str, ...] = ()) -> None:
		for p in sorted(src.rglob("*")):
			rel = p.relative_to(src).as_posix()
			if p.is_file() and "__pycache__" not in p.parts and not rel.startswith(skip):
				self.file(f"{dest}/{rel}", p.read_bytes(), 0o755 if os.access(p, os.X_OK) and p.suffix in ("", ".so") else 0o644)


class ZipWriter(Writer):
	def __init__(self, path: Path) -> None:
		super().__init__(path)
		self.zip = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9)

	def file(self, name: str, data: bytes, mode: int = 0o644) -> None:
		info = zipfile.ZipInfo(f"{top()}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
		info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, (0o100000 | mode) << 16
		self.zip.writestr(info, data)

	def close(self) -> None:
		self.zip.close()


class TarWriter(Writer):
	"""tar.xz: keeps the executable bits and the Python's symlinks (python3 -> python3.13)."""

	def __init__(self, path: Path) -> None:
		super().__init__(path)
		self.tar = tarfile.open(path, "w:xz", preset=9)

	def file(self, name: str, data: bytes, mode: int = 0o644) -> None:
		info = tarfile.TarInfo(f"{top()}/{name}")
		info.size, info.mode, info.mtime = len(data), mode, 1767225600
		self.tar.addfile(info, io.BytesIO(data))

	def link(self, name: str, target: str) -> None:
		info = tarfile.TarInfo(f"{top()}/{name}")
		info.type, info.linkname, info.mode, info.mtime = tarfile.SYMTYPE, target, 0o777, 1767225600
		self.tar.addfile(info)

	def close(self) -> None:
		self.tar.close()


class DirWriter(Writer):
	def file(self, name: str, data: bytes, mode: int = 0o644) -> None:
		p = self.path / top() / name
		p.parent.mkdir(parents=True, exist_ok=True)
		p.write_bytes(data)
		p.chmod(mode | 0o200)

	def link(self, name: str, target: str) -> None:
		print(f"  skipped symlink {name} -> {target}")


def build(system: str, as_dir: bool) -> Path:
	target = TARGETS[system]
	v = version()
	print(f"{system}: {program_name()} {v}")
	python = download(target["python"], target["sha256"])
	dist = ROOT / "dist"
	dist.mkdir(exist_ok=True)
	if as_dir:
		out = dist / top()
		shutil.rmtree(out, ignore_errors=True)
		writer: Writer = DirWriter(dist)
	else:
		out = dist / f"{top()}-{v}-{date.today():%Y%m%d}-{target['archive']}"
		# written as .part, renamed when complete: a build that stops leaves no archive that looks whole (2026-12-14)
		part = out.with_name(out.name + ".part")
		writer = ZipWriter(part) if out.suffix == ".zip" else TarWriter(part)
	with tarfile.open(python) as tar:                            # the Python: python/... in the release archive
		for m in tar:
			if any(f"/{s}" in f"/{m.name}" for s in SKIP_PYTHON):
				continue
			if m.issym():
				writer.link(m.name, m.linkname)
			elif m.isfile():
				writer.file(m.name, tar.extractfile(m).read(), 0o755 if m.mode & 0o111 else 0o644)
	with tempfile.TemporaryDirectory() as tmp:
		packages = Path(tmp) / "site-packages"
		install_packages(target, packages)
		writer.tree(packages, target["site_packages"], SKIP_PACKAGES)
	for name, data in gateway_files().items():
		writer.file(name, data)
	for package in OWN:
		writer.tree(ROOT / package, package, ("_edition.py", "_package.py"))
	writer.file("brackfast_orders/_package.py", b"PACKAGE = True              # written by tools/build_dist.py: updates.built()\n")
	if BETA:
		writer.file("brackfast_orders/_edition.py", b"BETA = True                 # written by tools/build_dist.py --beta\n")
	for doc in DOCS:
		writer.file(doc, (ROOT / doc).read_bytes())
	if system == "windows":
		writer.file("brackfast-orders.cmd", WINDOWS_LAUNCHER.replace("\n", "\r\n").encode())
		writer.file("brackfast-gateway.cmd", GATEWAY_WINDOWS_LAUNCHER.replace("\n", "\r\n").encode())
		writer.file("LICENSES.txt", LICENSES.replace("\n", "\r\n").encode())
	else:
		writer.file("brackfast-orders", LINUX_LAUNCHER.encode(), 0o755)
		writer.file("brackfast-gateway", GATEWAY_LINUX_LAUNCHER.encode(), 0o755)
		writer.file("LICENSES.txt", LICENSES.encode())
	text = readme(v)
	writer.file("README.txt", (text.replace("\n", "\r\n") if system == "windows" else text).encode())
	# the libraries' notices and license texts (Dear ImGui, GLFW and the fonts have no files of their own in
	# site-packages); the About tab shows this file
	licenses = subprocess.run(["uv", "run", "--no-sync", "--project", str(ROOT), "python", "-m", "brackfast_orders.about",
		*(["--beta"] if BETA else [])], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
	licenses = licenses.replace("\r\n", "\n")          # stdout on Windows has \r\n already: once, not \r\r\n
	writer.file("THIRD-PARTY-LICENSES.txt", (licenses.replace("\n", "\r\n") if system == "windows" else licenses).encode())
	writer.close()
	if not as_dir:
		part.replace(out)
	size = sum(p.stat().st_size for p in out.rglob("*")) if out.is_dir() else out.stat().st_size
	print(f"  -> {out.relative_to(ROOT)} ({size / 1e6:.0f} MB)")
	return out


def main() -> None:
	p = argparse.ArgumentParser(description="Build Brackfast Orders for Windows and Linux (Python source).")
	p.add_argument("--windows", action="store_true")
	p.add_argument("--linux", action="store_true")
	p.add_argument("--dir", action="store_true", help="Windows as a folder dist/brackfast-orders[-beta] instead of the zip")
	p.add_argument("--beta", action="store_true", help="the beta's name and update channel (every build is paper only)")
	a = p.parse_args()
	global BETA
	BETA = a.beta
	systems = ["windows"] if a.dir else [s for s in TARGETS if getattr(a, s)] or list(TARGETS)
	v = version()
	# before building: a release without its changes stops here; a development build takes "## Next"
	notes = changes(v) if is_release(v) else dev_changes(v)
	for system in systems:
		build(system, a.dir)
	if notes is None:
		print(f"no changes file: {v} is not a release, and CHANGELOG.md has no '## Next'")
	elif not a.dir:
		out = ROOT / "dist" / f"{top()}-{v}-changes.md"     # named as the archive: the site pairs them
		out.write_text(notes, encoding="utf-8", newline="\n")
		print(f"  -> {out.relative_to(ROOT)} (CHANGELOG.md's {v if is_release(v) else 'Next'})")


if __name__ == "__main__":
	main()

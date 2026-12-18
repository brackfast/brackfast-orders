"""Check for updates, and install one: "Update and restart".

The check: the website's Download page lists its files in ``download/index.json`` (../company/tools/make_downloads.py: name,
size, SHA-256, and the signature). This program's archives are ``brackfast-orders-<version>-<date>-<system>.<ext>`` (a
beta: ``brackfast-orders-beta-...``; up to 2026-11 ``brackfast-...``), for this system. Nothing is sent but the request itself (the version in the
User-Agent); no account, no key. A failed check says so in Settings -> About and is otherwise quiet.

The update, only when the user asks (the chart's note, Settings -> About), only in a built program (not from the
sources) whose folder can be written:
1. ``download``: the archive into the folder next to the program's, checked against the index's size and SHA-256 and
   against its Ed25519 signature (../company/tools/sign_release.py; the public key is ``PUBLIC_KEY``: whoever controls the web
   server still can not make Brackfast install anything unsigned), then unpacked next to it (``<folder>.new``).
2. ``restart``: a helper script (cmd on Windows, sh on Linux) waits until this Brackfast has ended, renames its folder
   to ``<folder>.old`` (the previous version stays there until the next update), moves the new one in its place and
   starts it; if a move fails, the old folder goes back and starts. Settings, license and log are in the user's
   settings folder, not in the program's: they stay.

``BRACKFAST_UPDATE_URL`` replaces ``INDEX_URL`` (a test server): the signature check still applies.

Brackfast Charts uses this too (brackfast_charts/updates.py, 2026-12-14): ``UpdateCheck`` takes the product
("brackfast-charts"), the program's name, its launcher, the User-Agent, how it knows it is built and its download
page; its helper also waits for the processes it names (the gateway Charts started, which runs from its folder).
An archive's name may carry a local version after "+" (Charts' builds: 0.1.0+g1a2b3c4): it is not compared.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, ed25519, edition

INDEX_URL = os.environ.get("BRACKFAST_UPDATE_URL") or "https://brackfast.io/download/index.json"
DOWNLOAD_PAGE = "https://brackfast.io/download.html"             # where the user downloads it
PUBLIC_KEY = "f985f363aabcb864c4cb4b1a8a0eeec5a4cb2fe3f8ca074c2b4bf78481f2a2cd"   # ../company/tools/sign_release.py's key
TIMEOUT = 10.0
SYSTEM = "windows" if sys.platform == "win32" else f"{sys.platform}-{platform.machine().lower()}"   # as build_dist.py
PROGRAM = "brackfast-orders.cmd" if sys.platform == "win32" else "brackfast-orders"     # the package's launcher

log = logging.getLogger("brackfast_orders.updates")
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\.dev(\d+))?")
_STAGES = {"a": 0, "b": 1, "rc": 2}

IDLE, CHECKING, NEWEST, AVAILABLE, FAILED = "idle", "checking", "newest", "available", "failed"
DOWNLOADING, READY, INSTALL_FAILED = "downloading", "ready", "install failed"


def version_key(version: str) -> tuple | None:
	"""Orders versions: 0.2.0.dev3 < 0.2.0a1 < 0.2.0b1 < 0.2.0rc1 < 0.2.0 (None: not a version)."""
	m = _VERSION.match(version)
	if m is None:
		return None
	major, minor, patch, stage, number, dev = m.groups()
	if stage:
		rank, n = _STAGES[stage], int(number)
	elif dev is not None:
		rank, n = -1, int(dev)                   # a development version comes before its release
	else:
		rank, n = 3, 0
	return int(major), int(minor), int(patch), rank, n


def is_prerelease(version: str) -> bool:
	key = version_key(version)
	return key is not None and key[3] < 3


def newest_entry(files: list[dict], product: str = "brackfast-orders", system: str = SYSTEM,
		prereleases: bool = False) -> tuple[str, dict] | None:
	"""(version, index entry) of the newest download for ``product`` on ``system`` (pre-releases only if asked)."""
	# <product>-<version>[+local][-yyyymmdd]-<system>.<ext>: the date in the name is optional (Brackfast Charts' archives
	# without it since 2026-12-16; Brackfast Orders' with it)
	pattern = re.compile(rf"^{re.escape(product)}-(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)(?:\+[0-9A-Za-z.]+)?(?:-\d{{8}})?-"
		rf"{re.escape(system)}\.")
	best: tuple | None = None
	found = None
	for entry in files:
		m = pattern.match(str(entry.get("name", "")))
		if m is None:
			continue
		key = version_key(m.group(1))
		if key is None or (key[3] < 3 and not prereleases):
			continue
		if best is None or key > best:
			best, found = key, (m.group(1), entry)
	return found


def newest(names: list[str], product: str = "brackfast-orders", system: str = SYSTEM, prereleases: bool = False) -> str | None:
	"""The newest version among the download names for ``product`` on ``system`` (pre-releases only if asked)."""
	found = newest_entry([{"name": n} for n in names], product, system, prereleases)
	return found[0] if found else None


def release_message(name: str, sha256: str) -> bytes:
	"""What ../company/tools/sign_release.py signs: the file's name and SHA-256 (a signature fits no other file)."""
	return f"brackfast-release-v1\n{name}\n{sha256}".encode("utf-8")


def signed(entry: dict, public_key: str = PUBLIC_KEY) -> bool:
	"""Whether the index entry's signature is the release key's, over its name and SHA-256."""
	try:
		return ed25519.verify(bytes.fromhex(public_key), release_message(entry["name"], entry["sha256"]),
			bytes.fromhex(entry.get("sig", "")))
	except (KeyError, ValueError, TypeError):
		return False


def built() -> bool:
	"""Running from the package (tools/build_dist.py writes brackfast_orders/_package.py into it), not from the
	sources. Until 2026-11-30 the package was a Nuitka build."""
	try:
		from . import _package                    # noqa: F401  (only in the package)
	except ImportError:
		return False
	return True


def install_dir() -> Path:
	"""The program's folder (brackfast-orders / brackfast-orders-beta, wherever it was unpacked): the package's Python
	is its python/ folder (sys.prefix), the launcher next to it."""
	return Path(sys.prefix).resolve().parent if built() else Path(sys.argv[0]).resolve().parent


class UpdateCheck:
	"""One check, or one download, at a time, in a thread of its own; the UI reads ``state``, ``latest``, ``text``
	and ``progress``."""

	def __init__(self, url: str = INDEX_URL, current: str = __version__, fetch=None, system: str = SYSTEM,
			folder: Path | None = None, public_key: str = PUBLIC_KEY, opener=None, *, product: str = "",
			name: str = "Brackfast Orders", program: str = PROGRAM, agent: str = "BrackfastOrders",
			is_built=None, page: str = DOWNLOAD_PAGE) -> None:
		self.url = url
		self._product = product                   # the archives' name ("": Brackfast Orders', by its edition)
		self.name = name                          # the program's name in the texts
		self.program = program                    # the launcher an archive must have
		self.agent = agent                        # the User-Agent's name (with the version: all that is sent)
		self._built = is_built or built
		self.page = page                          # the download page
		self.current = current
		self.system = system
		self.state = IDLE
		self.latest = ""                          # the newer version, when AVAILABLE (and on)
		self.entry: dict = {}                     # its index entry (name, size, sha256, sig)
		self.text = ""                            # for Settings -> About
		self.progress = 0.0                       # of the download, 0 - 1
		self.checked: datetime | None = None
		self.folder = folder                      # the program's folder (None: install_dir())
		self.public_key = public_key
		self.staged: Path | None = None           # the new version, unpacked, ready to be moved in
		self._fetch = fetch or self._get
		self._open = opener or self._open_url
		self._lock = threading.Lock()

	@property
	def product(self) -> str:
		if self._product:
			return self._product
		return "brackfast-orders-beta" if edition.BETA else "brackfast-orders"

	# -- the check -------------------------------------------------------------------------------

	def start(self) -> None:
		"""Check in the background (a second start while one runs: nothing)."""
		with self._lock:
			if self.state in (CHECKING, DOWNLOADING, READY):
				return
			self.state, self.text = CHECKING, "checking ..."
		threading.Thread(target=self.run, name="update check", daemon=True).start()

	def run(self) -> None:
		try:
			index = json.loads(self._fetch(self.url))
			files = [f for f in index.get("files", []) if isinstance(f, dict)]
		except Exception as exc:                  # unreachable, no such file, not JSON
			self._done(FAILED, "", f"The update server was not reached ({type(exc).__name__}).")
			log.info("update check: %s not reached: %s", self.url, exc)
			return
		found = newest_entry(files, self.product, self.system, prereleases=is_prerelease(self.current))
		current = version_key(self.current)
		if found and current is not None and version_key(found[0]) > current:
			self.entry = found[1]
			self._done(AVAILABLE, found[0], f"{self.name} {found[0]} is available (this is {self.current}).")
			log.info("update check: %s available (running %s)", found[0], self.current)
		else:
			self._done(NEWEST, "", f"{self.name} {self.current} is the newest version.")

	def _done(self, state: str, latest: str, text: str) -> None:
		with self._lock:
			self.state, self.latest, self.text = state, latest, text
			self.checked = datetime.now(timezone.utc)

	def _get(self, url: str) -> bytes:
		request = urllib.request.Request(url, headers={"User-Agent": f"{self.agent}/{self.current}",
			"Accept": "application/json"})
		with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
			return response.read(1_000_000)

	# -- the update ---------------------------------------------------------------------------

	def why_not_installable(self) -> str:
		"""Why "Update and restart" can not run here ("" when it can): then the download page instead."""
		if not self._built():
			return "Running from the sources: download the new version."
		if sys.platform not in ("win32", "linux"):
			return "No automatic update on this system: download the new version."
		if not self.entry.get("sig"):
			return "This version is not signed: download it from the website."
		folder = self.folder or install_dir()
		try:
			probe = folder.parent / f".{folder.name}-write-test"
			probe.write_bytes(b"")
			probe.unlink()
		except OSError:
			return f"{folder.parent} can not be written: download the new version."
		return ""

	def start_download(self) -> None:
		"""Download, check and unpack the newer version in the background; READY when it can restart into it."""
		with self._lock:
			if self.state != AVAILABLE:
				return
			self.state, self.progress, self.text = DOWNLOADING, 0.0, f"Downloading {self.name} {self.latest} ..."
		threading.Thread(target=self.download, name="update download", daemon=True).start()

	def download(self) -> None:
		folder = self.folder or install_dir()
		name = str(self.entry.get("name", ""))
		part = folder.parent / f".{name}.part"
		staging = folder.with_name(folder.name + ".new")
		try:
			if not signed(self.entry, self.public_key):
				raise UpdateError("the signature does not match: not installed")
			url = self.download_url(name)
			size = int(self.entry["size"])
			digest = hashlib.sha256()
			got = 0
			with self._open(url) as response, part.open("wb") as f:
				while chunk := response.read(1 << 16):
					f.write(chunk)
					digest.update(chunk)
					got += len(chunk)
					self.progress = min(got / size, 1.0) if size else 0.0
					if got > size:
						raise UpdateError("the download is larger than listed")
			if got != size or digest.hexdigest() != self.entry["sha256"]:
				raise UpdateError("the download does not match the list (size or SHA-256)")
			if staging.exists():
				shutil.rmtree(staging)
			top = unpack(part, staging)
			if not (staging / top / self.program).is_file():
				raise UpdateError(f"the archive has no {top}/{self.program}")
			self.staged = staging / top
			with self._lock:
				self.state, self.text = READY, f"{self.name} {self.latest} is ready: restart to use it."
			log.info("update: %s downloaded, checked and unpacked to %s", name, staging)
		except Exception as exc:
			with self._lock:
				self.state, self.text = INSTALL_FAILED, f"The update failed: {exc}"
			log.warning("update: %s failed: %s", name, exc)
			shutil.rmtree(staging, ignore_errors=True)
		finally:
			part.unlink(missing_ok=True)

	def download_url(self, name: str) -> str:
		"""Where an archive of the index is downloaded from: next to the index. (The one place a subscriber's key
		would go, should downloads ever need one; the check itself stays anonymous.)"""
		return urllib.parse.urljoin(self.url, name)

	def restart(self, restart: bool = True, also: tuple[int, ...] = ()) -> bool:
		"""Start the helper that swaps the folders once this Brackfast has ended (the caller quits right after), and
		the processes ``also`` (Charts: the gateway it started, from its folder). False: nothing staged."""
		if self.state != READY or self.staged is None:
			return False
		folder = self.folder or install_dir()
		script = write_helper(os.getpid(), folder, self.staged, restart, self.program, also)
		log.info("update: restarting into %s (helper %s)", self.latest, script)
		# in the folder above: Windows renames no folder that is a process's current one (and Brackfast's is often
		# its own folder, started by a double-click or a shortcut)
		if sys.platform == "win32":
			subprocess.Popen(["cmd.exe", "/c", str(script)], close_fds=True, cwd=str(folder.parent),
				creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
		else:
			subprocess.Popen(["/bin/sh", str(script)], close_fds=True, start_new_session=True, cwd=str(folder.parent))
		return True

	def _open_url(self, url: str):
		request = urllib.request.Request(url, headers={"User-Agent": f"{self.agent}/{self.current}"})
		return urllib.request.urlopen(request, timeout=60)


class UpdateError(Exception):
	pass


def unpack(archive: Path, target: Path) -> str:
	"""The archive into ``target`` (made); returns its one top folder. Paths out of it are refused."""
	target.mkdir(parents=True)
	root = target.resolve()
	if archive.name.endswith(".zip") or zipfile.is_zipfile(archive):
		with zipfile.ZipFile(archive) as z:
			names = z.namelist()
			for n in names:
				if not (root / n).resolve().is_relative_to(root):
					raise UpdateError(f"a path out of the archive: {n}")
			z.extractall(target)
	else:
		with tarfile.open(archive) as t:
			names = t.getnames()
			t.extractall(target, filter="data")         # no paths out of it, no links out; modes kept
	tops = {n.replace("\\", "/").split("/", 1)[0] for n in names if n.strip("/")}
	if len(tops) != 1:
		raise UpdateError("the archive has not one top folder")
	return tops.pop()


def write_helper(pid: int, folder: Path, new: Path, restart: bool = True, program: str = PROGRAM,
		also: tuple[int, ...] = ()) -> Path:
	"""The script that swaps ``folder`` for ``new`` once process ``pid`` (and those in ``also``) has ended, and starts
	``program`` in it. Written next to the folder (``<folder>.update.cmd`` / ``.sh``); a log line in
	``<folder>.update.log``."""
	pids = [pid, *[p for p in also if p and p != pid]]
	old = folder.with_name(folder.name + ".old")
	staging = new.parent
	log_file = folder.with_name(folder.name + ".update.log")
	if sys.platform == "win32":
		script = folder.with_name(folder.name + ".update.cmd")
		lines = [
			# Windows' own tools by their full path: a PATH with other ones first (Git's find.exe) must not matter
			"@echo off", '"%SystemRoot%\\System32\\chcp.com" 65001 >nul', 'cd /d "%~dp0"',
			'set "SYS=%SystemRoot%\\System32"',
			f'set "TARGET={folder}"', f'set "NEW={new}"', f'set "STAGE={staging}"',
			f'set "OLD={old}"', f'set "LOG={log_file}"', f'set "RESTART={1 if restart else 0}"',
			"set /a WAITED=0",
		]
		for k, p in enumerate(pids):                         # until Brackfast (and ``also``) has ended (2 minutes at most)
			lines += [
				f":wait{k}",
				f'"%SYS%\\tasklist.exe" /FI "PID eq {p}" /NH 2>nul | "%SYS%\\find.exe" "{p}" >nul',
				f"if errorlevel 1 goto gone{k}",
				"set /a WAITED+=1",
				"if %WAITED% GEQ 120 goto failed",
				'"%SYS%\\ping.exe" -n 2 127.0.0.1 >nul',
				f"goto wait{k}",
				f":gone{k}",
			]
		lines += [
			'if exist "%OLD%" rmdir /S /Q "%OLD%"',
			"set /a TRIES=0",
			":swap",                                         # its files may stay locked a moment after it ended
			'move "%TARGET%" "%OLD%" >nul 2>&1',
			"if not errorlevel 1 goto moved",
			"set /a TRIES+=1",
			"if %TRIES% GEQ 20 goto failed",
			'"%SYS%\\ping.exe" -n 2 127.0.0.1 >nul',
			"goto swap",
			":moved",
			'move "%NEW%" "%TARGET%" >nul 2>&1',
			"if errorlevel 1 goto restore",
			'rmdir /S /Q "%STAGE%" 2>nul',
			'echo %DATE% %TIME% updated>>"%LOG%"',
			"goto start",
			":restore",
			'move "%OLD%" "%TARGET%" >nul 2>&1',
			":failed",
			'echo %DATE% %TIME% failed: the old version kept>>"%LOG%"',
			":start",
			'if "%RESTART%"=="0" goto end',
			# a launcher (.cmd) run here, in this hidden console: `start` would open a console of its own (cmd /K) that
			# stays, its current folder the new one, and the next update could not move it (seen 2026-12-18)
			(f'call "%TARGET%\\{program}"' if program.lower().endswith((".cmd", ".bat"))
				else f'start "" "%TARGET%\\{program}"'),
			":end",
			'del "%~f0"',
		]
		script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
	else:
		script = folder.with_name(folder.name + ".update.sh")

		def q(p: Path) -> str:
			return "'" + str(p).replace("'", "'\\''") + "'"
		lines = [
			"#!/bin/sh", 'cd "$(dirname "$0")"',
			f"PIDS='{' '.join(map(str, pids))}'; TARGET={q(folder)}; NEW={q(new)}; STAGE={q(staging)}; OLD={q(old)}; "
			f"LOG={q(log_file)}",
			"i=0; LEFT=",
			'for PID in $PIDS; do',
			'  while kill -0 "$PID" 2>/dev/null; do i=$((i+1)); [ $i -ge 240 ] && break; sleep 0.5; done',
			'  kill -0 "$PID" 2>/dev/null && LEFT="$LEFT $PID"',
			'done',
			'if [ -n "$LEFT" ]; then echo "$(date) failed: still running:$LEFT" >>"$LOG"',
			'else rm -rf "$OLD"',
			'  if mv "$TARGET" "$OLD"; then',
			'    if mv "$NEW" "$TARGET"; then rm -rf "$STAGE"; echo "$(date) updated" >>"$LOG"',
			'    else mv "$OLD" "$TARGET"; echo "$(date) failed: the old version kept" >>"$LOG"; fi',
			'  else echo "$(date) failed: the old version kept" >>"$LOG"; fi',
			"fi",
			f'[ {1 if restart else 0} = 1 ] && nohup "$TARGET/{program}" >/dev/null 2>&1 &',
			'rm -f "$0"',
		]
		script.write_text("\n".join(lines) + "\n", encoding="utf-8")
		script.chmod(0o755)
	return script

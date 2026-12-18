"""Check for updates: the newest version in the website's download index against the running one."""
import json

from brackfast_orders import edition, updates

NAMES = ["alpaca-gateway-0.3.0-20261201-windows-x86_64.zip", "brackfast-0.9.0-20261201-windows.zip", "brackfast-orders-0.1.0-20261116-windows.zip",
	"brackfast-orders-0.2.0-20261201-windows.zip", "brackfast-orders-0.2.1-20261205-linux-x86_64.tar.xz",
	"brackfast-orders-0.3.0b1-20261210-windows.zip", "brackfast-orders-beta-0.2.5-20261206-windows.zip", "brackfast-orders-0.2.0-changes.md"]


def test_version_order():
	keys = [updates.version_key(v) for v in ("0.2.0.dev3+g12ab", "0.2.0a1", "0.2.0b1", "0.2.0rc1", "0.2.0", "0.2.1")]
	assert keys == sorted(keys) and len(set(keys)) == 6
	assert updates.version_key("0.0.0+unknown") < updates.version_key("0.1.0")
	assert updates.version_key("nonsense") is None


def test_newest_for_this_system_and_product():
	assert updates.newest(NAMES, "brackfast-orders", "windows") == "0.2.0"                       # no pre-release, no other system
	assert updates.newest(NAMES, "brackfast-orders", "windows", prereleases=True) == "0.3.0b1"
	assert updates.newest(NAMES, "brackfast-orders", "linux-x86_64") == "0.2.1"
	assert updates.newest(NAMES, "brackfast-orders-beta", "windows") == "0.2.5"                  # the beta: its own archives
	assert updates.newest(NAMES, "brackfast-orders", "macos") is None


def _check(current, names=NAMES, fail=False):
	def fetch(url):
		if fail:
			raise OSError("no route")
		return json.dumps({"files": [{"name": n} for n in names]}).encode()
	c = updates.UpdateCheck(current=current, fetch=fetch, system="windows")
	c.run()                                                                               # what start's thread runs
	return c


def test_check_results():
	c = _check("0.1.0")
	assert (c.state, c.latest) == (updates.AVAILABLE, "0.2.0") and "0.2.0 is available" in c.text
	assert _check("0.2.0").state == updates.NEWEST
	assert _check("0.2.1.dev4+gabc").latest == "0.3.0b1"                                  # a development build: as a pre-release
	releases = [n for n in NAMES if "b1" not in n]
	assert _check("0.2.1.dev4+gabc", releases).state == updates.NEWEST                    # newer than any release
	assert _check("0.3.0a1").latest == "0.3.0b1"                                          # a pre-release: pre-releases too
	failed = _check("0.1.0", fail=True)
	assert failed.state == updates.FAILED and "not reached" in failed.text and failed.latest == ""


def test_beta_looks_for_beta_archives(monkeypatch):
	monkeypatch.setattr(edition, "BETA", True)
	c = updates.UpdateCheck(current="0.2.0", fetch=lambda url: b"{}")
	assert c.product == "brackfast-orders-beta"


def test_urls_are_the_website():
	assert updates.INDEX_URL == "https://brackfast.io/download/index.json"
	assert updates.DOWNLOAD_PAGE == "https://brackfast.io/download.html"


# -- Update and restart ------------------------------------------------------------------------------------------

import hashlib
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

crypto = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

KEY = crypto.Ed25519PrivateKey.generate()
PUBLIC = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def _archive(top="brackfast-orders-beta", files=None) -> bytes:
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w") as z:
		for name, data in (files or {f"{top}/{updates.PROGRAM}": b"new program", f"{top}/README.txt": b"0.3.0"}).items():
			z.writestr(name, data)
	return buf.getvalue()


def _entry(name, data, key=KEY):
	sha = hashlib.sha256(data).hexdigest()
	return {"name": name, "size": len(data), "sha256": sha, "sig": key.sign(updates.release_message(name, sha)).hex()}


class _Opener:
	def __init__(self, data):
		self.data, self.urls = data, []

	def __call__(self, url):
		self.urls.append(url)
		return io.BytesIO(self.data)


def _installed(tmp_path) -> Path:
	folder = tmp_path / "brackfast-orders-beta"
	folder.mkdir()
	(folder / updates.PROGRAM).write_bytes(b"old program")
	return folder


def _install(tmp_path, data, entry, opener=None):
	opener = opener or _Opener(data)
	u = updates.UpdateCheck(url="https://brackfast.io/download/index.json", current="0.2.0",
		folder=_installed(tmp_path), public_key=PUBLIC, opener=opener)
	u.state, u.latest, u.entry = updates.AVAILABLE, "0.3.0", entry
	u.download()
	return u, opener


def test_signed_entries():
	data = b"x" * 100
	entry = _entry("brackfast-orders-0.3.0-20261201-windows.zip", data)
	assert updates.signed(entry, PUBLIC)
	assert not updates.signed({**entry, "name": "brackfast-orders-0.4.0-20261201-windows.zip"}, PUBLIC)   # another file
	assert not updates.signed({**entry, "sha256": "0" * 64}, PUBLIC)
	assert not updates.signed(entry)                                       # not the release key
	assert not updates.signed({k: v for k, v in entry.items() if k != "sig"}, PUBLIC)


def test_download_checks_and_unpacks(tmp_path):
	data = _archive()
	name = "brackfast-orders-beta-0.3.0-20261201-windows.zip"
	u, opener = _install(tmp_path, data, _entry(name, data))
	assert u.state == updates.READY, u.text
	assert opener.urls == [f"https://brackfast.io/download/{name}"]          # next to the index
	assert (u.staged / updates.PROGRAM).read_bytes() == b"new program"
	assert u.staged.parent == tmp_path / "brackfast-orders-beta.new" and u.progress == 1.0
	assert not list(tmp_path.glob(".*.part"))                               # the download is gone


@pytest.mark.parametrize("change", ["data", "signature", "key"])
def test_download_refuses_what_does_not_match(tmp_path, change):
	data = _archive()
	name = "brackfast-orders-beta-0.3.0-20261201-windows.zip"
	entry = _entry(name, data, key=crypto.Ed25519PrivateKey.generate() if change == "key" else KEY)
	if change == "signature":
		entry["sig"] = ("0" if entry["sig"][0] != "0" else "1") + entry["sig"][1:]
	opener = _Opener(data + b"tampered" if change == "data" else data)
	u, _ = _install(tmp_path, data, entry, opener)
	assert u.state == updates.INSTALL_FAILED and u.staged is None
	assert not (tmp_path / "brackfast-orders-beta.new").exists()
	assert (tmp_path / "brackfast-orders-beta" / updates.PROGRAM).read_bytes() == b"old program"
	if change != "data":
		assert opener.urls == []                                            # not even downloaded


def test_archive_paths_out_of_it_are_refused(tmp_path):
	data = _archive(files={"../evil.txt": b"x", f"brackfast-orders-beta/{updates.PROGRAM}": b"p"})
	name = "brackfast-orders-beta-0.3.0-20261201-windows.zip"
	u, _ = _install(tmp_path, data, _entry(name, data))
	assert u.state == updates.INSTALL_FAILED and "out of the archive" in u.text
	assert not (tmp_path / "evil.txt").exists() and not (tmp_path.parent / "evil.txt").exists()


def test_not_installable_from_the_sources():
	assert "sources" in updates.UpdateCheck().why_not_installable()          # the tests run from the sources


@pytest.mark.skipif(sys.platform != "win32", reason="the cmd helper")
def test_helper_swaps_the_folders_once_the_program_ended(tmp_path):
	folder = _installed(tmp_path)
	(folder / "settings-stay-elsewhere.txt").write_text("old")
	staged = tmp_path / "brackfast-orders-beta.new" / "brackfast-orders-beta"
	staged.mkdir(parents=True)
	(staged / updates.PROGRAM).write_bytes(b"new program")
	running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])     # Brackfast, still ending
	script = updates.write_helper(running.pid, folder, staged, restart=False)
	# started from inside the program folder (as Brackfast's own current folder often is): the script must leave it,
	# Windows renames no folder that is a process's current one (the first end-to-end test failed so)
	done = subprocess.run(["cmd.exe", "/c", str(script)], capture_output=True, timeout=90, cwd=str(folder))
	assert running.poll() is not None                                       # it waited for the process
	assert (folder / updates.PROGRAM).read_bytes() == b"new program"
	old = tmp_path / "brackfast-orders-beta.old"
	assert (old / updates.PROGRAM).read_bytes() == b"old program" and (old / "settings-stay-elsewhere.txt").exists()
	assert not (tmp_path / "brackfast-orders-beta.new").exists()
	assert "updated" in (tmp_path / "brackfast-orders-beta.update.log").read_text(), done


def test_another_product_by_parameters(tmp_path):
	"""Brackfast Charts (2026-12-14): its own archives (with a local version after "+", not compared), its name, its
	launcher, its User-Agent, its own built check; the same signature check."""
	names = ["brackfast-charts-0.1.0+g1a2b3c4-20261214-windows.zip", "brackfast-charts-0.1.1+g5e6f7a8.dirty-20261216-windows.zip",
		"brackfast-orders-0.9.0-20261216-windows.zip"]
	assert updates.newest(names, "brackfast-charts", "windows") == "0.1.1"
	index = json.dumps({"files": [{"name": n} for n in names]}).encode()
	u = updates.UpdateCheck(url="https://brackfast.io/download/index.json", current="0.1.0", fetch=lambda url: index,
		system="windows", product="brackfast-charts", name="Brackfast Charts", program="brackfast-charts.cmd",
		agent="BrackfastCharts", is_built=lambda: False)
	u.run()
	assert (u.state, u.latest, u.product) == (updates.AVAILABLE, "0.1.1", "brackfast-charts")
	assert u.text == "Brackfast Charts 0.1.1 is available (this is 0.1.0)." and "sources" in u.why_not_installable()
	assert u.download_url(names[1]) == f"https://brackfast.io/download/{names[1]}"
	data = _archive("brackfast-charts", {"brackfast-charts/brackfast-charts.cmd": b"charts", "brackfast-charts/x": b""})
	folder = tmp_path / "brackfast-charts"
	folder.mkdir()
	u = updates.UpdateCheck(url="https://brackfast.io/download/index.json", current="0.1.0", folder=folder,
		public_key=PUBLIC, opener=_Opener(data), program="brackfast-charts.cmd", name="Brackfast Charts")
	u.state, u.latest, u.entry = updates.AVAILABLE, "0.1.1", _entry(names[1], data)
	u.download()
	assert u.state == updates.READY and u.text == "Brackfast Charts 0.1.1 is ready: restart to use it."


@pytest.mark.skipif(sys.platform != "win32", reason="the cmd helper")
def test_helper_waits_for_the_processes_named_too(tmp_path):
	folder = _installed(tmp_path)
	staged = tmp_path / "brackfast-orders-beta.new" / "brackfast-orders-beta"
	staged.mkdir(parents=True)
	(staged / updates.PROGRAM).write_bytes(b"new program")
	app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
	gateway = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])     # ends after the app
	script = updates.write_helper(app.pid, folder, staged, restart=False, also=(gateway.pid,))
	subprocess.run(["cmd.exe", "/c", str(script)], capture_output=True, timeout=90, cwd=str(tmp_path))
	assert gateway.poll() is not None and (folder / updates.PROGRAM).read_bytes() == b"new program"


def test_a_name_without_a_date():
	"""(2026-12-16) Brackfast Charts' archives are named without commit and date: brackfast-charts-0.1.1-windows.zip.
	Read as well as the dated names; "+dirty" (uncommitted changes) still gives the version."""
	names = ["brackfast-charts-0.1.0-20261216-windows.zip", "brackfast-charts-0.1.1-windows.zip",
		"brackfast-charts-0.1.1-linux-x86_64.tar.xz", "brackfast-charts-0.1.2+dirty-windows.zip"]
	assert updates.newest(names[:3], "brackfast-charts", "windows") == "0.1.1"
	assert updates.newest(names[:3], "brackfast-charts", "linux-x86_64") == "0.1.1"
	assert updates.newest(names, "brackfast-charts", "windows") == "0.1.2"


def test_the_helper_runs_a_launcher_in_its_own_hidden_console(tmp_path):
	"""2026-12-18: `start "" launcher.cmd` opened a console (cmd /K) that stayed, its current folder the new one, so
	the next update could not move that folder. A .cmd is called in the helper's hidden console now."""
	folder = tmp_path / "app"
	folder.mkdir()
	if sys.platform != "win32":
		return
	text = updates.write_helper(1, folder, tmp_path / "app.new" / "app", program="brackfast-charts.cmd").read_text()
	assert 'call "%TARGET%\\brackfast-charts.cmd"' in text and 'start "" "%TARGET%\\brackfast-charts.cmd"' not in text
	text = updates.write_helper(1, folder, tmp_path / "app.new" / "app", program="other.exe").read_text()
	assert 'start "" "%TARGET%\\other.exe"' in text

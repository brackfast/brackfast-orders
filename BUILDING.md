# Building and releasing Brackfast Orders

Brackfast Orders is distributed as its source code with its own Python, never compiled (until 2026-11-30 it was a
Nuitka build): what runs is what is on GitHub. One script builds it, `tools/build_dist.py`, as the Brackfast
Gateway's. Both archives are built on Windows; nothing needs a compiler.

| | Windows | Linux |
|---|---|---|
| Result | `dist/brackfast-orders-<version>-<date>-windows.zip` | `dist/brackfast-orders-<version>-<date>-linux-x86_64.tar.xz` |
| Start | `brackfast-orders.cmd` (pythonw: no console window) | `./brackfast-orders`, prints to its terminal |
| Settings, log | `%APPDATA%\Brackfast Orders` | `~/.config/Brackfast Orders` |

The sibling folder `../brackfast-gateway` must be next to this one: the build copies the whole gateway package from it
(`brackfast_gateway/`, beside `brackfast_orders/`, with the gateway's LICENSE and USER-README.md as
`brackfast_gateway/README.txt`), plus `brackfast-gateway.cmd` / `brackfast-gateway` and `LICENSES.txt` (which part is
under which license). Orders starts that gateway when none runs (`brackfast_gateway.autostart`); in the app's folder
the gateway reads `%APPDATA%\brackfastgw\config.cfg`. Run `uv sync` in the gateway once for its `_version.py`.
ibkrio, the Interactive Brokers client, is part of the gateway (`brackfast_gateway/ibkrio/`, MIT) since 2026-12-07.

```bash
uv run --no-project tools/build_dist.py               # Windows and Linux
uv run --no-project tools/build_dist.py --windows     # one of them (--linux)
uv run --no-project tools/build_dist.py --dir         # Windows as the folder dist/brackfast-orders, to try it
uv run --no-project tools/build_dist.py --beta        # the beta's names: dist/brackfast-orders-beta-<version>-...
```

- **What is in it:** `brackfast_orders/` and `brackfast_gateway/` as source, `python/` (python-build-standalone 3.13, as uv's, checked
  against a pinned SHA-256) with the locked packages from `uv.lock` (wheels for the target platform; imgui_bundle's demos
  left out), the launchers (Orders, the gateway), `LICENSE.md`, `LICENSES.txt`, `README.txt`, `THIRD-PARTY-LICENSES.txt` (Orders'
  libraries include all the gateway's). About 130 MB unpacked.
- **Only in the archive:** `brackfast_orders/_package.py` (`updates.built()`: "Update and restart" works in the package,
  not from the sources) and, with `--beta`, `brackfast_orders/_edition.py`. Both are gitignored.
- **The Python and the wheels** are downloaded once into `build/cache`.
- **Close Brackfast Orders** started from `.venv` before building: the build reinstalls the package there for its version.
- **Checked 2026-11-30:** the Windows folder (`--dir --beta`) started with `brackfast-orders.cmd` (the window, the log,
  the connection), and from its own Python: imports, `built()`, `install_dir()`, the license file. "Update and restart"
  (`--update`) from that package to the zip signed as 9.9.9 on a local test server (`BRACKFAST_UPDATE_URL`): downloaded,
  checked, unpacked, the folders swapped, the new one started from its .cmd. The Linux archive of 0.6.0 in WSL (Ubuntu 22.04, glibc 2.35;
  `wsl -d Ubuntu-22.04` on this PC): unpacked, its imports, `built()`, `install_dir()`, the license file, and
  `./brackfast-orders` opened its window through WSLg and tried to connect. Not yet on Linux: an update, a session
  against a gateway.
- **Path length:** Windows allows 260 characters per path. The package's longest path is about 110 characters
  (imgui_bundle's examples are left out for that), and the update unpacks into `<folder>.new/<top>/`: a folder deeper
  than about 90 characters (a test folder in AppData\Local\Temp\claude\...) makes the update fail.

### Beta (paper accounts only)

Every build is paper only (`brackfast_orders/edition.py`). `--beta` only names it: the title bar says "Brackfast Orders
Beta", the folder and archive are `brackfast-orders-beta` (unpacked next to the full program, not over it), README.txt
starts with a note, the changes file is `brackfast-orders-beta-<version>-changes.md`, and its update check looks for the
beta's archives. From the sources: `uv run python -m brackfast_orders --beta`.

### The betas built with Nuitka (0.5.0 and older)

Their updater expects `brackfast-orders-beta/brackfast-orders.exe` in the archive and starts it after the update: it
refuses the source package ("the archive has no ..."), so they show the failure and the download page. Their users
download the new version once by hand; from then on the update works again.

## What users get

The archive holds the program, `README.txt` and `THIRD-PARTY-LICENSES.txt`:

- **`README.txt`:** [USER-README.md](USER-README.md) with the version as its title: starting, the gateways,
  the chart, the panel, settings, the license. Keep it up to date when something users see changes.
- **Changes per version:** [CHANGELOG.md](CHANGELOG.md) has a section `## X.Y.Z` per release, written for
  users. A release build writes it to `dist/brackfast-orders-<version>-changes.md` next to the archive, for the
  website, and stops before compiling if the section is missing. A development build (`0.1.1.dev3+g...`) writes `## Next`, the changes since the last release, if there is such a section. A beta names it `brackfast-orders-beta-<version>-changes.md`, as its archive.

## Version numbers

The version is defined in one place: a git tag `vX.Y.Z` on the commit. Nothing in the files holds it.

- **`pyproject.toml`** has `dynamic = ["version"]`: hatch-vcs takes the version from git when uv
  installs or builds Brackfast.
- **`brackfast_orders/_version.py`**: written at the same time (not in git). `brackfast.__version__` comes from
  it; that is what Brackfast Orders shows, for example in its title and in `brackfast --help`.
- **The build** reinstalls Brackfast Orders first, so it always has the current version. It uses the version for
  the archive's name and the exe's file properties.

| The commit | Version |
|---|---|
| tagged `v0.2.0`, nothing uncommitted | `0.2.0` |
| 3 commits after `v0.2.0` | `0.2.1.dev3+g<commit>` |
| with uncommitted changes | `...+g<commit>.d<date>` |
| no tag yet | `0.0.1.devN+g<commit>` |

A build of a commit that is not a release (a `.dev` or `+` version) gets a warning. A beta's tag is `v0.2.0b1`.
uv reinstalls Brackfast Orders by itself after a commit or a new tag (`cache-keys` in `pyproject.toml`).

Brackfast Orders uses the usual *MAJOR.MINOR.PATCH* scheme:

| Change | Example | When |
|---|---|---|
| PATCH | 0.1.0 → 0.1.1 | Fixes only |
| MINOR | 0.1.1 → 0.2.0 | New features |
| MAJOR | 0.9.0 → 1.0.0 | The first public release. After that, changes users must adapt to (settings, gateway protocol). |

While it is unpublished, stay on 0.x. Release 1.0.0 when you publish.

A test version for a few people can carry a suffix, `0.2.0b1` (beta 1). The archive is named with
it, while Windows' file properties show only `0.2.0`.

### Releasing a version

1. **Test:** `uv run pytest`. Add the version's section to CHANGELOG.md, and commit everything.
2. **Tag:** the tag is the version.
   ```bash
   git tag -a v0.2.0 -m "Brackfast Orders 0.2.0"
   git push origin main v0.2.0
   ```
3. **Check:** `uv run brackfast --help` shows `Brackfast Orders 0.2.0`.
4. **Build:** `uv run --no-project tools/build_dist.py --beta` (both systems, on Windows).
5. **Pass on:** the two archives in `dist/`, for example on the website (below).

Or ask Claude to "release 0.2.0", and it does steps 1–4.

### On the website

The website and its tools (download list, signing, upload, local preview) are in `../company` since 2026-11-30:
`../company/WEBSITE.md` says how a release goes online.

### Tags

A tag is a git feature: a permanent name for one commit. A branch moves on with every commit; a
tag stays on the commit it was made on. So `v0.2.0` always names exactly the code that went into
the 0.2.0 archives.

| Command | What it does |
|---|---|
| `git tag -a v0.2.0 -m "Brackfast Orders 0.2.0"` | Tags the current commit. `-a` (annotated) also records who made the tag, when, and a message; that is the usual kind for releases. |
| `git push origin v0.2.0` | Sends the tag to the server. A plain `git push` doesn't send tags. |
| `git tag` | Lists the tags. |
| `git show v0.2.0` | Shows the tag, its message and its commit. |
| `git diff v0.2.0 main` | Shows what changed since the release. |
| `git checkout v0.2.0` | Switches the folder to exactly that release's code, for example to rebuild it. `git checkout main` returns. |
| `git tag -d v0.2.0` | Deletes a tag made by mistake. If it was already pushed, also run `git push origin --delete v0.2.0`. |

Once a version has been passed on, leave its tag alone. Fix things in a new version instead.

If the git server has a web interface (Gitea and Forgejo do), pushed tags appear there under Tags
or Releases.

### The gateway protocol has its own version

`PROTOCOL_VERSION` in brackfast_gateway (currently 2) is separate from Brackfast Orders' version. Brackfast Orders sends
its protocol version when it connects, and the Brackfast Gateway refuses a client with another one. When a release needs a newer protocol,
note it in the release notes, because users then need a newer Brackfast Gateway too.

## Icon

The logo is `assets/logo.svg`. The exe's icon (`assets/brackfast.ico`) and the window's icon
(`brackfast_orders/icon_data.py`) are drawn from the same shapes by a tool; after changing the logo, run it again:

```bash
uv run --no-project --with pillow tools/make_icon.py
```

## Third-party licenses

Every build contains `THIRD-PARTY-LICENSES.txt`: every library Brackfast Orders ships with its copyright and
full license text, as their licenses require. The build makes it from `brackfast_orders/about.py`, and the
About tab of Brackfast Orders' settings shows the same, under Libraries and License texts.

- **A new dependency:** add it to `LIBRARIES` in `brackfast_orders/about.py`; a test checks that each entry
  has a license text.
- **To read it without building:** `uv run python -m brackfast_orders.about`.

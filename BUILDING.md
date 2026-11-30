# Building and releasing Brackfast Orders

Brackfast Orders is distributed as a compiled program, never as source. One script builds it:
`tools/build_exe.py`. It compiles Brackfast Orders, brackfast_gateway's protocol module and ibkrio to machine code
with Nuitka. It then packs them, together with Python and all packages, into a folder that runs
without installing anything.

Nuitka builds only for the system it runs on. So the Windows version is built on Windows, and the
Linux version on Linux (WSL on this PC).

| | Windows | Linux |
|---|---|---|
| Built on | Windows | Linux / WSL |
| Needs | uv, Visual Studio with C++ | uv, gcc, patchelf |
| Result | `dist/brackfast-orders-<version>-<date>-windows.zip` | `dist/brackfast-orders-<version>-<date>-linux-x86_64.tar.xz` |
| Program | `brackfast-orders.exe`, no console window | `brackfast-orders`, prints to its terminal |
| Errors | `brackfast-orders.err.txt` next to the exe | in the terminal |
| Settings, log | `%APPDATA%\Brackfast Orders` | `~/.config/Brackfast Orders` |

The sibling folder `../brackfast-gateway` must be next to the brackfast folder: the build takes the
protocol module from it. ibkrio is part of Brackfast Orders (`ibkrio/`), pardus is not needed.

## Windows

```bash
uv run --no-project tools/build_exe.py           # the zip to pass on
uv run --no-project tools/build_exe.py --dir     # dist/brackfast-orders-windows as a folder, to try it out
```

- **Build time:** the first build takes about 10 minutes. Later builds are quicker, because
  `dist/build-windows` keeps Nuitka's work.
- **Size:** the program folder is about 120 MB.
- **No sources:** the script stops if any of our source files ended up in the build.

### Beta (paper accounts only)

```bash
uv run --no-project tools/build_exe.py --beta    # dist/brackfast-orders-beta-<version>-<date>-windows.zip
```

- **What it is:** Brackfast Orders that refuses live accounts. On a gateway logged in to a live account it shows nothing
  of the account and sends no command; the chart says why. Paper works as in the full program; no license key.
- **How:** the build writes `brackfast_orders/_edition.py` (`BETA = True`, not in git) for the compile and removes it
  afterwards (`brackfast_orders/edition.py`). The compiled program has it built in: there is no option that turns it off.
- **Names:** the title bar and the exe's product name say "Brackfast Orders Beta", the folder and archive are
  `brackfast-orders-beta` (unpacked next to the full program, not over it), README.txt starts with a note. Its changes file is `brackfast-orders-beta-<version>-changes.md` ("Brackfast Orders Beta").
- **From the sources:** `uv run python -m brackfast_orders --beta` runs the same.

## Linux (WSL)

Once, in the Ubuntu or Debian terminal:

```bash
sudo apt update && sudo apt install -y gcc patchelf libgl1
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then build from the same folder Windows uses:

```bash
cd /mnt/c/Users/joach/Documents/brackfast-orders
uv run --no-project tools/build_exe.py
```

- **Separate environment:** on Linux the packages go into `.venv-linux-x86_64`, so Windows'
  `.venv` stays untouched.
- **Try it:** `--dir` builds a folder, then `./dist/brackfast-orders-linux-x86_64/brackfast-orders` opens the window on the
  Windows desktop.
- **Which systems it runs on:** the program runs on Linux systems with the same or a newer glibc
  than the build system. Build on an older distribution (Ubuntu 22.04 or Debian 12) to reach more
  systems.
- **Size:** about 36 MB to download as `.tar.xz`, 170 MB unpacked. The libraries are not stripped:
  `strip` breaks the ones Nuitka has patched.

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
4. **Build:** build on Windows and in WSL from the same commit.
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

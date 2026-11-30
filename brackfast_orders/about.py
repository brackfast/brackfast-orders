"""What Settings -> About shows: version, copyright and the libraries Brackfast is built on, each
with its author and license; and THIRD-PARTY-LICENSES.txt, the license texts their licenses ask to ship.

The built program (tools/build_exe.py) has no package metadata: the build writes the file next to it
(``python -m brackfast_orders.about > THIRD-PARTY-LICENSES.txt``) and the program reads it from there."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from . import __version__

PRODUCT = "Brackfast Orders"
COPYRIGHT = "Copyright (c) 2026 Brackfast. Source available under FSL-1.1-MIT."      # the product, no person (later the company)
DISCLAIMER = ("Not affiliated with or endorsed by Alpaca or Interactive Brokers. Trading involves risk; the "
	"software comes without warranty of any kind.")
LICENSES_FILE = "THIRD-PARTY-LICENSES.txt"

MIT = """\
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions
of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
IN THE SOFTWARE.
"""

ZLIB = """\
This software is provided 'as-is', without any express or implied warranty. In no event will the authors be held
liable for any damages arising from the use of this software.

Permission is granted to anyone to use this software for any purpose, including commercial applications, and to
alter it and redistribute it freely, subject to the following restrictions:

1. The origin of this software must not be misrepresented; you must not claim that you wrote the original
   software. If you use this software in a product, an acknowledgment in the product documentation would be
   appreciated but is not required.
2. Altered source versions must be plainly marked as such, and must not be misrepresented as being the original
   software.
3. This notice may not be removed or altered from any source distribution.
"""

# ed25519.py's point arithmetic: the code of RFC 8032, section 6, under the Revised BSD License that the IETF
# Trust's Legal Provisions (TLP 5.0, section 4.c) give code components of RFCs (until 2021 called "Simplified").
RFC8032 = """\
Copyright (c) 2017 IETF Trust and the persons identified as the document authors. All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

- Redistributions of source code must retain the above copyright notice, this list of conditions and the following
  disclaimer.
- Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the
  following disclaimer in the documentation and/or other materials provided with the distribution.
- Neither the name of Internet Society, IETF or IETF Trust, nor the names of specific contributors, may be used to
  endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE
USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""


@dataclass(frozen=True)
class Library:
	name: str
	author: str                 # copyright holder(s)
	license: str
	url: str
	package: str = ""           # the Python distribution: its version and its license files
	text: str = ""              # the license text when the distribution has none: a constant, "file:<path in
	                            # imgui_bundle>", "ofl:<copyright line>" (the SIL OFL after it), or "python"
	                            # (the interpreter's LICENSE.txt)

	@property
	def version(self) -> str:
		if not self.package:
			return ""
		try:
			return metadata.version(self.package)
		except metadata.PackageNotFoundError:
			return ""

	def texts(self) -> list[tuple[str, str]]:
		"""(name, text) of its license files."""
		if self.text == "python":
			base = Path(sys.base_prefix)
			found = [*base.glob("LICENSE*"), *base.glob("lib/python3*/LICENSE*")]
			return [(found[0].name, found[0].read_text(encoding="utf-8", errors="replace"))] if found else []
		if self.text.startswith("ofl:"):          # its copyright line, then the OFL from Inconsolata's file
			ofl = Path(_imgui_bundle_folder(), "assets/fonts/Inconsolata-LICENSE-OFL.txt")
			body = ofl.read_text(encoding="utf-8", errors="replace") if ofl.is_file() else ""
			start = body.find("-" * 20)
			return [("", f"{self.text[4:]}\n\n{body[start:] if start >= 0 else body}")] if body else []
		if self.text.startswith("file:"):
			path = Path(_imgui_bundle_folder(), self.text[5:])
			return [(path.name, path.read_text(encoding="utf-8", errors="replace"))] if path.is_file() else []
		if self.text:
			return [("", self.text)]
		try:
			dist = metadata.distribution(self.package)
		except metadata.PackageNotFoundError:
			return []
		files = [f for f in dist.files or () if "licenses/" in f.as_posix() or f.name.upper().startswith(("LICEN", "COPYING", "NOTICE"))]
		paths = [(f.as_posix().split("licenses/", 1)[-1], Path(dist.locate_file(f))) for f in files]
		texts: dict[str, str] = {}           # text -> name: a file in the metadata and in the package once
		for name, path in sorted(paths):
			if path.is_file():
				texts.setdefault(path.read_text(encoding="utf-8", errors="replace"), name)
		return [(name, text) for text, name in texts.items()]


def _imgui_bundle_folder() -> str:
	import imgui_bundle
	return str(Path(imgui_bundle.__file__).parent)


LIBRARIES = [
	Library("Python", "the Python Software Foundation", "PSF License Agreement", "https://www.python.org",
		text="python"),
	Library("Nuitka (runtime parts in the compiled program)", "Kay Hayen", "Apache License 2.0", "https://nuitka.net",
		text="file:assets/fonts/Roboto/LICENSE.txt"),
	Library("Dear ImGui", "Omar Cornut", "MIT License", "https://github.com/ocornut/imgui",
		text="Copyright (c) 2014-2026 Omar Cornut\n\n" + MIT),
	Library("ImPlot", "Evan Pezent", "MIT License", "https://github.com/epezent/implot",
		text="Copyright (c) 2020-2024 Evan Pezent\n\n" + MIT),
	Library("Dear ImGui Bundle and Hello ImGui", "Pascal Thomet", "MIT License",
		"https://github.com/pthom/imgui_bundle", "imgui-bundle"),
	Library("GLFW", "Marcus Geelnard and Camilla Löwy", "zlib/libpng License", "https://www.glfw.org",
		text="Copyright (c) 2002-2006 Marcus Geelnard\nCopyright (c) 2006-2019 Camilla Löwy\n\n" + ZLIB),
	Library("Droid Sans font", "Google", "Apache License 2.0", "https://fonts.google.com/specimen/Droid+Sans",
		text="file:assets/fonts/Roboto/LICENSE.txt"),
	Library("Roboto font", "Google", "Apache License 2.0", "https://fonts.google.com/specimen/Roboto",
		text="file:assets/fonts/Roboto/LICENSE.txt"),
	Library("Inconsolata font", "the Inconsolata Project Authors", "SIL Open Font License 1.1",
		"https://github.com/cyrealtype/Inconsolata", text="file:assets/fonts/Inconsolata-LICENSE-OFL.txt"),
	Library("Font Awesome icon fonts", "Fonticons, Inc. (Dave Gandy)", "SIL Open Font License 1.1",
		"https://fontawesome.com", text="ofl:Font Awesome Free fonts: Copyright (c) Fonticons, Inc. (https://fontawesome.com)"),
	Library("Latin Modern Math font", "the GUST e-foundry", "GUST Font License", "https://www.gust.org.pl",
		text="file:assets/fonts/latex/GUST-FONT-LICENSE.txt"),
	Library("NumPy", "the NumPy Developers (bundled: OpenBLAS, LAPACK, GCC runtime and others)",
		"BSD 3-Clause License and the licenses of the bundled libraries", "https://numpy.org", "numpy"),
	Library("aiohttp", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/aiohttp",
		"aiohttp"),
	Library("aiohappyeyeballs", "J. Nick Koston", "PSF License 2.0", "https://github.com/aio-libs/aiohappyeyeballs",
		"aiohappyeyeballs"),
	Library("aiosignal", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/aiosignal",
		"aiosignal"),
	Library("frozenlist", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/frozenlist",
		"frozenlist"),
	Library("multidict", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/multidict",
		"multidict"),
	Library("propcache", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/propcache",
		"propcache"),
	Library("yarl", "the aio-libs contributors", "Apache License 2.0", "https://github.com/aio-libs/yarl", "yarl"),
	Library("attrs", "Hynek Schlawack and the attrs contributors", "MIT License", "https://www.attrs.org", "attrs"),
	Library("idna", "Kim Davies and contributors", "BSD 3-Clause License", "https://github.com/kjd/idna", "idna"),
	Library("msgspec", "Jim Crist-Harif", "BSD 3-Clause License", "https://github.com/jcrist/msgspec", "msgspec"),
	Library("Ed25519 signature check (reference code of RFC 8032, section 6)",
		"the IETF Trust and the persons identified as the document authors", "Revised BSD License",
		"https://www.rfc-editor.org/rfc/rfc8032", text=RFC8032),
	Library("tzdata", "the Python Software Foundation (data: IANA tz database, public domain)",
		"Apache License 2.0", "https://github.com/python/tzdata", "tzdata"),
]


def title() -> str:
	from . import edition
	return f"{edition.name()} {__version__}"


def third_party_text() -> str:
	"""THIRD-PARTY-LICENSES.txt: every library with its notice and full license texts."""
	rule = "=" * 72
	out = [f"{title()}\n{COPYRIGHT}\n\nThis software uses the following third-party software.\nTheir copyright "
		"notices and licenses follow.\n"]
	for lib in LIBRARIES:
		version = f" {lib.version}" if lib.version else ""
		out.append(f"\n{rule}\n{lib.name}{version}\n{lib.author}\n{lib.license}\n{lib.url}\n{rule}\n")
		for name, text in lib.texts():
			out.append(f"\n--- {name} ---\n\n{text.strip()}\n" if name else f"\n{text.strip()}\n")
	return "".join(out)


def licenses_text() -> str:
	"""The license texts: the file next to the built program, else made from the installed packages."""
	path = Path(sys.argv[0]).resolve().parent / LICENSES_FILE
	if path.is_file():
		return path.read_text(encoding="utf-8", errors="replace")
	return third_party_text()


def licenses_path() -> Path:
	"""THIRD-PARTY-LICENSES.txt to open: the file next to the built program; from the sources (none there) written to
	the temp folder from the installed packages."""
	path = Path(sys.argv[0]).resolve().parent / LICENSES_FILE
	if path.is_file():
		return path
	import tempfile
	path = Path(tempfile.gettempdir()) / f"brackfast-orders-{LICENSES_FILE}"
	path.write_text(third_party_text(), encoding="utf-8")
	return path


def open_licenses() -> None:
	"""THIRD-PARTY-LICENSES.txt in the system's text viewer."""
	path = licenses_path()
	if sys.platform == "win32":
		import os
		os.startfile(path)                              # noqa: the default app for .txt
	else:
		import subprocess
		subprocess.Popen(["xdg-open", str(path)])


if __name__ == "__main__":
	if "--beta" in sys.argv[1:]:                      # build_exe.py --beta: the file's title says Brackfast Beta
		from . import edition
		edition.BETA = True
	sys.stdout.reconfigure(encoding="utf-8")
	sys.stdout.write(third_party_text())

"""Paper accounts only, in every build and from the sources.

Brackfast Orders trades on paper accounts (and the Brackfast Gateway's simulated account) only: connected to a live
account, ``Session`` shows nothing of it and sends no command. There is no switch for it. Live trading comes with a
later version.

``BETA`` only names the program and its release channel: a beta build (``tools/build_exe.py --beta``) has
``brackfast_orders/_edition.py`` with ``BETA = True`` compiled in (the build writes it and removes it again; not in
git); from the sources, ``--beta`` does the same. Its title says "Beta" and its updates are the
``brackfast-orders-beta-...`` archives (updates.py).
"""
from __future__ import annotations

try:
	from ._edition import BETA as BUILT_BETA      # a beta build
except ImportError:
	BUILT_BETA = False

BETA: bool = BUILT_BETA                            # app.main sets it from --beta too
PAPER_ONLY = "Brackfast Orders works with paper accounts only"


def name() -> str:
	return "Brackfast Orders Beta" if BETA else "Brackfast Orders"

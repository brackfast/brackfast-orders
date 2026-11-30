"""Brackfast Orders: bracket orders clicked into a chart, sent through a broker gateway."""
try:
	from ._version import __version__   # from the git tag, written when uv installs / builds Brackfast Orders
except ImportError:                     # never installed (uv sync writes it)
	__version__ = "0.0.0+unknown"

"""Entry point of the compiled Brackfast Orders (tools/build_exe.py): the same as ``python -m brackfast_orders``.

Not named brackfast_orders.py: as the script, its folder comes first on sys.path and it would shadow the package.
"""
import sys

from brackfast_orders.app import main

sys.exit(main())

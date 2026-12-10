# silkroute: alias of silkroute.core.render_dir
"""Moved to ``silkroute.core.render_dir`` (#3092, epic #3084).

This name stays importable until v1.0: importing it hands back the moved
module itself, so both names are the same module object, and a monkeypatch through
either name patches the one module.
"""
import sys

from silkroute.core import render_dir as _impl

sys.modules[__name__] = _impl

# silkroute: alias of silkroute.route.autorouter.fr_watchdog
"""Moved to ``silkroute.route.autorouter.fr_watchdog`` (#3089, epic #3084).

This name stays importable until v1.0: importing it hands back the moved
module itself, so both names are the same module object, and a monkeypatch through
either name patches the one module.
"""
import sys

from silkroute.route.autorouter import fr_watchdog as _impl

sys.modules[__name__] = _impl

# silkroute: alias of silkroute.layout.authoring.isolation_rules
"""Moved to ``silkroute.layout.authoring.isolation_rules`` (#3091, epic #3084).

This name stays importable until v1.0: importing it hands back the moved
module itself, so both names are the same module object, and a monkeypatch through
either name patches the one module.
"""
import sys

from silkroute.layout.authoring import isolation_rules as _impl

sys.modules[__name__] = _impl

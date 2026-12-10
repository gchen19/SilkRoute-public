# silkroute: alias of silkroute.parts.extraction.pin_function_extractor
"""Moved to ``silkroute.parts.extraction.pin_function_extractor`` (#3092, epic #3084).

This name stays importable until v1.0: importing it hands back the moved
module itself, so both names are the same module object, and a monkeypatch through
either name patches the one module.
"""
import sys

from silkroute.parts.extraction import pin_function_extractor as _impl

sys.modules[__name__] = _impl

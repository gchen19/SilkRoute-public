# silkroute: alias of silkroute.authoring.review.models
"""Moved to ``silkroute.authoring.review.models`` (#3092, epic #3084).

This name stays importable until v1.0: importing it hands back the moved
module itself, so both names are the same module object, and a monkeypatch through
either name patches the one module.
"""
import sys

from silkroute.authoring.review import models as _impl

sys.modules[__name__] = _impl

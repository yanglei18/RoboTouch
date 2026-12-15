"""Compatibility for existing engine imports. Use robotouch in new code."""

from robotouch._legacy import redirect

redirect(__name__, "robotouch")

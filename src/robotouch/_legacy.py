"""Redirect legacy imports without executing a module under two names."""

import sys
from importlib import import_module
from importlib.machinery import SourceFileLoader
from importlib.util import find_spec, spec_from_file_location


class _AliasLoader(SourceFileLoader):
    """Use the original file for python -m, but share module state on import."""

    def __init__(self, name, path, canonical):
        super().__init__(name, path)
        self.canonical = canonical

    def exec_module(self, module):
        sys.modules[self.name] = import_module(self.canonical)


class _AliasFinder:
    def __init__(self, old, new):
        self.prefix = old + "."
        self.target = new + "."

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(self.prefix):
            return None
        canonical = self.target + fullname[len(self.prefix):]
        spec = find_spec(canonical)
        if spec is None or not spec.has_location:
            return None
        loader = _AliasLoader(fullname, spec.origin, canonical)
        return spec_from_file_location(fullname, spec.origin, loader=loader)


def redirect(old: str, new: str) -> None:
    # Installed only when a caller explicitly imports a legacy package.
    package = import_module(new)
    sys.meta_path.insert(0, _AliasFinder(old, new))
    sys.modules[old] = package

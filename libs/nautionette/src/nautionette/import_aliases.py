"""Denkzeug import names sharing existing implementation and serialization identity.

Do not forward __path__ alone: that executes submodules twice under different
names and duplicates settings, databases and connection pools. These aliases are
for imports, not replacement ``python -m`` service entrypoints. Bootstrap package
trees on the startup thread before concurrent consumers use both spellings;
arbitrary cross-name concurrent cold imports are not supported.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from collections.abc import Sequence
from types import ModuleType

ALIASES = {
    "denkzeug": "nautionette",
    "denkzeug_backend": "nautionette_backend",
    "denkzeug_worker": "nautionette_worker",
    "denkzeug_workflow_mcp": "nautionette_workflow_mcp",
}


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, target: str) -> None:
        self.target = target

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType | None:
        return None  # Let import machinery initialize a disposable alias shell.

    def exec_module(self, module: ModuleType) -> None:
        # Replace the shell, never mutate the canonical module's metadata even
        # temporarily. Canonical reload and pickling identities remain intact.
        sys.modules[module.__name__] = importlib.import_module(self.target)


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        root, separator, child = fullname.partition(".")
        if not separator or root not in ALIASES:
            return None
        canonical = ALIASES[root] + "." + child
        # Importlib may capture the alias parent's shim path before waiting for
        # that parent to finish. Resolve against the canonical parent's live path
        # instead. Only consult loaded modules here: importing a parent under the
        # global import lock could deadlock a concurrent import.
        parent = sys.modules.get(canonical.rpartition(".")[0])
        canonical_path = getattr(parent, "__path__", path)
        cached = sys.modules.get(canonical)
        spec = getattr(cached, "__spec__", None) or importlib.machinery.PathFinder.find_spec(
            canonical, canonical_path
        )
        if spec is None:
            return None
        return importlib.machinery.ModuleSpec(
            fullname, _AliasLoader(canonical), is_package=spec.submodule_search_locations is not None
        )


_finder = _AliasFinder()


def install_alias(name: str) -> ModuleType:
    """Install one explicitly packaged root alias, resolving descendants lazily."""
    canonical = ALIASES[name]
    if _finder not in sys.meta_path:
        sys.meta_path.insert(0, _finder)
    module = importlib.import_module(canonical)
    sys.modules[name] = module
    return module

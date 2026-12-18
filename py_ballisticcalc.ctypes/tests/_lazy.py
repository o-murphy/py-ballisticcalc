"""A module imported on first use, so that a module the wrapper does not have yet (or cannot import) fails the tests that need it,
one by one, with the ImportError in the report, instead of skipping them (``pytest.importorskip``) or breaking the collection.

The failure is ``pytest.fail`` (not an ImportError): several tests expect an ImportError from the wrapper, and a missing module
must not satisfy ``pytest.raises(ImportError)``."""

import importlib

import pytest


class lazy:
    def __init__(self, name: str):
        object.__setattr__(self, "_name", name)

    def _module(self):
        try:
            return importlib.import_module(self._name)
        except ImportError as exc:
            pytest.fail(f"cannot import {self._name}: {exc!r}", pytrace=False)

    def __getattr__(self, attr):
        if attr.startswith("__"):  # what pytest and inspect probe a module-level object for
            raise AttributeError(attr)
        return getattr(self._module(), attr)

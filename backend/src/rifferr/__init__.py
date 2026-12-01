"""Rifferr: user-defined music-import workflows with beets as the primary library backend."""

import importlib.metadata

#: PACKAGING-5: one source, the package metadata (the git tag at release).
__version__ = importlib.metadata.version("rifferr")

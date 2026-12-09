"""Workspace domain model, resolution, and metadata compatibility tests.

The tests live in the ``asl_workspaces_*`` section modules, which run as shards.
"""

import unittest

from . import asl_workspaces_metadata as _metadata
from . import asl_workspaces_registry as _registry
from . import asl_workspaces_resolution as _resolution
from . import asl_workspaces_values as _values
from .support_base import load_section_tests

_PARTS = (_values, _registry, _resolution, _metadata)

ASL_TEST_SHARDS = (
    "tests.asl_workspaces_values",
    "tests.asl_workspaces_registry",
    "tests.asl_workspaces_resolution",
    "tests.asl_workspaces_metadata",
)


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load the focused test sections as one historical test module."""
    return load_section_tests(loader, *_PARTS)


if __name__ == "__main__":
    unittest.main()

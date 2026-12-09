# mypy: disable-error-code="name-defined,attr-defined,no-redef"
# ruff: noqa: E402, F403, F405, I001
from . import test_asl_typing_ratchet_shared as _shared

globals().update(
    {name: value for name, value in vars(_shared).items() if not name.startswith("__")}
)
from .test_asl_typing_ratchet_shared import *
from .support_base import load_section_tests
from .asl_typing_ratchet_section_codes import *
from .asl_typing_ratchet_modules_a_to_l import RATCHETED_MODULES_A_TO_L
from .asl_typing_ratchet_modules_m_to_z import RATCHETED_MODULES_M_TO_Z

REQUIRED_RATCHETED_MODULES = RATCHETED_MODULES_A_TO_L | RATCHETED_MODULES_M_TO_Z

#: The floor for the Checked table, same rule as the set above: clean under all
#: nine codes, but held off the Boundary table by the linter rather than by
#: mypy. Seeded with the two package modules that import the runner, which is a
#: rule neither of them could ever satisfy.


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)

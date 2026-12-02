"""Fixtures for the vacuity tests.

Each detector is exercised against a file that MUST be flagged and a file that
MUST NOT be, because a detector that fires on everything is as useless as one that
fires on nothing. Keeping these as source strings rather than files makes it
obvious that none of them depends on the surrounding repository.
"""

# --------------------------------------------------------------------------
# must be flagged
# --------------------------------------------------------------------------

TAUTOLOGY_SAME_CALL = '''
def test_square():
    assert square(3) == square(3)
'''

TAUTOLOGY_VIA_VARIABLE = '''
def test_area():
    result = area(2, 3)
    assert result == area(2, 3)
'''

TAUTOLOGY_DIFFERENT_SIDES = '''
def test_add():
    assert add(1, 2) == add(1, 2)
'''

NO_ASSERTION = '''
def test_imports():
    compute(10)
'''

UNREACHABLE_AFTER_RETURN = '''
def test_thing():
    value = compute(10)
    return value
    assert value == 42
'''

UNREACHABLE_IN_FALSE_BRANCH = '''
def test_dead():
    if False:
        assert compute(1) == 2
    assert compute(1) == 1
'''

UNREACHABLE_AFTER_RAISE = '''
def test_raises_first():
    raise RuntimeError("boom")
    assert compute(1) == 1
'''

SWALLOWED_BARE_EXCEPT = '''
def test_swallowed():
    try:
        assert compute(1) == 2
    except Exception:
        pass
'''

SWALLOWED_IMPORT_ERROR = '''
def test_swallowed_two():
    try:
        assert compare(1, 2) == 0
    except ImportError:
        pass
'''

SUPPRESSED_SKIP = '''
import pytest

@pytest.mark.skip(reason="not ready")
def test_skipped():
    assert compute(1) == 2
'''

SUPPRESSED_XFAIL = '''
import pytest

@pytest.mark.xfail
def test_expected_failure():
    assert compute(1) == 2
'''

SUPPRESSED_RUNTIME_SKIP = '''
def test_runtime_skip():
    skipTest("no database")
    assert compute(1) == 2
'''

MULTIPLE_PROBLEMS = '''
import pytest

@pytest.mark.skip
def test_everything_wrong():
    try:
        assert thing() == thing()
    except Exception:
        pass
'''


# --------------------------------------------------------------------------
# must NOT be flagged
# --------------------------------------------------------------------------

GOOD_COMPARES_LITERAL = '''
def test_square():
    assert square(3) == 9
'''

GOOD_COMPARES_DIFFERENT_CALLS = '''
def test_roundtrip():
    assert decode(encode(7)) == 7
'''

GOOD_TWO_VARIABLES_DISTINCT = '''
def test_distinct():
    got = compute(2)
    expected = 2 * compute(1)
    assert got == expected
'''

GOOD_ASSERTS_VIA_UNITTEST = '''
import unittest

class T(unittest.TestCase):
    def test_thing(self):
        self.assertEqual(square(3), 9)
'''

GOOD_RAISES_IS_AN_ASSERTION = '''
import pytest

def test_raises():
    with pytest.raises(ValueError):
        parse("bad")
'''

GOOD_ASSERTION_AFTER_CONDITIONAL = '''
def test_branch():
    value = compute(10)
    if value > 5:
        assert value == 10
'''

GOOD_EXCEPT_HANDLER_RERAISES = '''
def test_propagates():
    try:
        assert compute(1) == 1
    except Exception:
        raise
'''

GOOD_EXCEPT_HANDLER_ASSERTS = '''
def test_handler_checks():
    try:
        value = compute(1)
    except ValueError:
        assert False, "should not raise"
    assert value == 1
'''

GOOD_HELPER_DEFINES_ASSERTION = '''
def _check(value):
    assert value is not None
    return value

def test_uses_helper():
    _check(compute(1))
'''

GOOD_EMPTY_EXCEPT_WITH_STATEMENT = '''
def test_not_swallowed():
    try:
        value = compute(1)
    except ValueError:
        value = None
    assert value == 1
'''

GOOD_NOT_A_TEST_FUNCTION = '''
def helper_not_a_test():
    compute(1)
'''

GOOD_ASSERT_IN_NESTED_FUNCTION = '''
def test_outer():
    def inner():
        return 1
    assert inner() == 1
'''

GOOD_CLASS_SETUP = '''
import unittest

class T(unittest.TestCase):
    def setUp(self):
        self.value = compute(1)

    def test_value(self):
        self.assertEqual(self.value, 1)
'''

"""
Unit tests for the conversion of Java literals.
"""

import pytest

from qontinui_devtools.brobot_migration.core.java_literals import (
    append_comment,
    convert_comments,
    convert_java_literals,
    split_comments,
)


@pytest.mark.parametrize(
    ("java", "python"),
    [
        ("f(true, false, null)", "f(True, False, None)"),
        ("42L + 1_000l", "42 + 1_000"),
        ("0xFFL + 0x1F + 0b11L", "0xFF + 0x1F + 0b11"),
        ("1.5f + .5F + 2d + 1e5D + 3f", "1.5 + .5 + 2.0 + 1e5 + 3.0"),
        ("017 + 0 + 0L + 10", "0o17 + 0 + 0 + 10"),
        ("is(User.class, int.class)", "is(User, int)"),
        ("f(1L); // don't use 42L or User.class", "f(1); // don't use 42L or User.class"),
        ("/* 42L\n null */ f(1L /* 2L */)", "/* 42L\n null */ f(1 /* 2L */)"),
        ('f("""a "b 42L" null""", 1L, "", 2L)', 'f("""a "b 42L" null""", 1, "", 2)'),
        ('f("http://x", \'/\'); // http://y', 'f("http://x", \'/\'); // http://y'),
        ("a1L.b2d(x.nullable, trueish)", "a1L.b2d(x.nullable, trueish)"),
        ('f("42L User.class null", \'"\', 1L)', 'f("42L User.class null", \'"\', 1)'),
    ],
)
def test_convert_java_literals(java: str, python: str) -> None:
    """Test each kind of literal, and what only looks like one."""
    assert convert_java_literals(java) == python
    # Code that is converted twice stays as it is
    assert convert_java_literals(python) == python


def test_other_names_are_converted_by_the_caller() -> None:
    """Test that a literal, a string and a class are not taken for a name."""
    assert (
        convert_java_literals('userId.of(true, "userId", UserId.class, 5L)', str.upper)
        == 'USERID.OF(True, "userId", UserId, 5)'
    )


def test_split_comments() -> None:
    """Test that only a comment is taken for one."""
    assert split_comments(
        'get("http://x"); // see "http://y"\n// alone\n\nf(\'"\'); //\n'
        'g("""\n  http://z // no\n  """); // end\n/* a // b */ h();'
    ) == [
        ('get("http://x");', '# see "http://y"'),
        ("", "# alone"),
        ("", ""),
        ("f('\"');", "#"),
        ('g("""', ""),
        ("http://z // no", ""),
        ('""");', "# end"),
        ("/* a // b */ h();", ""),
    ]


def test_convert_comments() -> None:
    """Test that a // in a string stays."""
    assert convert_comments('f("http://x"); // a // b\ng();') == (
        'f("http://x"); # a // b\ng();'
    )


def test_append_comment() -> None:
    """Test code that became several lines."""
    assert append_comment("with a:\n    b", "# c") == ["with a:  # c", "    b"]
    assert append_comment("a", "") == ["a"]

import pytest
import click
from click.parser import _OptionParser


def test_custom_prefix_mapping_basic():
    parser = _OptionParser(prefix_mapping={"/" : "-"})
    class Dummy:
        _flag_needs_value = False
    obj = Dummy()
    parser.add_option(obj, ["-foo"], dest="foo", action="store_const", const=True)
    values, args, order = parser.parse_args(["/foo"])
    assert values.get("foo") is True


def test_custom_prefix_mapping_with_opt_prefixes():
    parser = _OptionParser(prefix_mapping={"/": "-", "++": "--"}, opt_prefixes=["/", "++"])
    class Dummy:
        _flag_needs_value = False
    obj1 = Dummy()
    obj2 = Dummy()
    parser.add_option(obj1, ["-bar"], dest="bar", action="store_const", const=True)
    parser.add_option(obj2, ["--baz"], dest="baz", action="store_const", const=True)
    
    values, args, order = parser.parse_args(["/bar", "++baz"])
    assert values.get("bar") is True
    assert values.get("baz") is True


def test_custom_prefix_mapping_takes_value():
    parser = _OptionParser(prefix_mapping={"/" : "-"})
    class Dummy:
        _flag_needs_value = False
    obj = Dummy()
    parser.add_option(obj, ["-name"], dest="name", action="store")
    values, args, order = parser.parse_args(["/name", "test_val"])
    assert values.get("name") == "test_val"


def test_custom_prefix_mapping_short_option():
    parser = _OptionParser(prefix_mapping={"/" : "-"})
    class Dummy:
        _flag_needs_value = False
    obj = Dummy()
    parser.add_option(obj, ["-v"], dest="v", action="store_const", const=True)
    values, args, order = parser.parse_args(["/v"])
    assert values.get("v") is True


def test_custom_prefix_mapping_unknown_option():
    parser = _OptionParser(prefix_mapping={"/" : "-"})
    with pytest.raises(click.NoSuchOption):
        parser.parse_args(["/unknown"])


def test_custom_prefix_mapping_interspersed_args():
    parser = _OptionParser(prefix_mapping={"/" : "-"})
    class Dummy:
        _flag_needs_value = False
    obj = Dummy()
    parser.add_option(obj, ["-flag"], dest="flag", action="store_const", const=True)
    values, args, order = parser.parse_args(["pos1", "/flag", "pos2"])
    assert values.get("flag") is True
    assert args == ["pos1", "pos2"]

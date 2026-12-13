import click
from click.testing import CliRunner


def test_choice_case_insensitive_flag_default():
    choice = click.Choice(["Foo", "Bar"])
    assert choice.case_insensitive is False
    assert choice.case_sensitive is True


def test_choice_case_insensitive_flag_true():
    choice = click.Choice(["Foo", "Bar"], case_insensitive=True)
    assert choice.case_insensitive is True
    assert choice.case_sensitive is False


def test_choice_case_insensitive_matching():
    choice = click.Choice(["Apple", "Banana"], case_insensitive=True)
    assert choice.convert("apple", None, None) == "Apple"
    assert choice.convert("BANANA", None, None) == "Banana"
    assert choice.convert("ApPlE", None, None) == "Apple"


def test_choice_case_insensitive_cli_integration():
    @click.command()
    @click.option("--fruit", type=click.Choice(["Apple", "Banana"], case_insensitive=True))
    def cli(fruit):
        click.echo(fruit)

    runner = CliRunner()
    result = runner.invoke(cli, ["--fruit", "apple"])
    assert result.exit_code == 0
    assert result.output.strip() == "Apple"


def test_choice_case_insensitive_invalid_raises():
    choice = click.Choice(["Apple", "Banana"], case_insensitive=True)
    try:
        choice.convert("orange", None, None)
    except click.BadParameter as e:
        assert "orange" in str(e)
    else:
        raise AssertionError("Expected BadParameter")


def test_choice_case_sensitive_strict():
    choice = click.Choice(["Apple", "Banana"], case_insensitive=False)
    assert choice.convert("Apple", None, None) == "Apple"
    try:
        choice.convert("apple", None, None)
    except click.BadParameter:
        pass
    else:
        raise AssertionError("Expected BadParameter for lowercase mismatch in case-sensitive mode")

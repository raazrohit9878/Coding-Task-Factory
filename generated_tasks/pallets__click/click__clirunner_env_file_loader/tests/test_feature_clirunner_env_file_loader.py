import os
import pytest
import click
from click.testing import CliRunner


def test_runner_env_file_init(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("FOO=bar\nBAR=baz\n", encoding="utf-8")

    @click.command()
    def cli():
        click.echo(f"{os.environ.get('FOO')}:{os.environ.get('BAR')}")

    runner = CliRunner(env_file=env_file)
    result = runner.invoke(cli)
    assert not result.exception
    assert result.output == "bar:baz\n"


def test_runner_env_file_invoke(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("CUSTOM_VAL=hello\n", encoding="utf-8")

    @click.command()
    def cli():
        click.echo(os.environ.get("CUSTOM_VAL"))

    runner = CliRunner()
    result = runner.invoke(cli, env_file=env_file)
    assert not result.exception
    assert result.output == "hello\n"


def test_runner_env_file_precedence(tmp_path):
    env_init = tmp_path / "init.env"
    env_init.write_text("KEY1=init_val\nKEY2=init_val\nKEY3=init_val\n", encoding="utf-8")

    env_invoke = tmp_path / "invoke.env"
    env_invoke.write_text("KEY2=invoke_val\nKEY3=invoke_val\n", encoding="utf-8")

    @click.command()
    def cli():
        click.echo(f"{os.environ.get('KEY1')},{os.environ.get('KEY2')},{os.environ.get('KEY3')},{os.environ.get('KEY4')}")

    runner = CliRunner(env_file=env_init, env={"KEY4": "env_arg_val"})
    result = runner.invoke(cli, env_file=env_invoke, env={"KEY3": "explicit_override"})
    assert not result.exception
    assert result.output == "init_val,invoke_val,explicit_override,env_arg_val\n"


def test_runner_env_file_parsing_features(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# This is a comment\n"
        "\n"
        "QUOTED_DOUBLE=\"hello world\"\n"
        "QUOTED_SINGLE='foo bar'\n"
        "SPACED_KEY = spaced_value \n"
        "\n"
        "# another comment\n",
        encoding="utf-8",
    )

    @click.command()
    def cli():
        click.echo(f"{os.environ.get('QUOTED_DOUBLE')}|{os.environ.get('QUOTED_SINGLE')}|{os.environ.get('SPACED_KEY')}")

    runner = CliRunner()
    result = runner.invoke(cli, env_file=env_file)
    assert not result.exception
    assert result.output == "hello world|foo bar|spaced_value\n"


def test_runner_env_file_not_found():
    @click.command()
    def cli():
        pass

    runner = CliRunner()
    with pytest.raises(FileNotFoundError):
        runner.invoke(cli, env_file="nonexistent_file_abc_123.env")

    with pytest.raises(FileNotFoundError):
        CliRunner(env_file="nonexistent_file_abc_123.env")

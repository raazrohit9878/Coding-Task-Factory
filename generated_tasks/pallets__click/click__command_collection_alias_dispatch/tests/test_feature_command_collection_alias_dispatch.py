import pytest
import click


def test_command_collection_basic_aliases(runner):
    g1 = click.Group("g1")

    @g1.command("hello")
    def hello_cmd():
        click.echo("Hello world")

    collection = click.CommandCollection(
        sources=[g1],
        aliases={"hi": "hello", "greetings": "hello"}
    )

    result = runner.invoke(collection, ["hi"])
    assert not result.exception
    assert result.output.strip() == "Hello world"

    result2 = runner.invoke(collection, ["greetings"])
    assert not result2.exception
    assert result2.output.strip() == "Hello world"


def test_command_collection_alias_listing(runner):
    g1 = click.Group("g1")

    @g1.command("foo")
    def foo_cmd():
        pass

    collection = click.CommandCollection(
        sources=[g1],
        aliases={"bar": "foo"}
    )

    commands = collection.list_commands(click.Context(collection))
    assert "foo" in commands
    assert "bar" in commands


def test_command_collection_prefix_map(runner):
    db_group = click.Group("db")

    @db_group.command("migrate")
    def db_migrate():
        click.echo("Database migrated")

    cache_group = click.Group("cache")

    @cache_group.command("clear")
    def cache_clear():
        click.echo("Cache cleared")

    collection = click.CommandCollection(
        sources=[db_group, cache_group],
        prefix_map={
            "db:": db_group,
            "cache:": cache_group,
        }
    )

    result = runner.invoke(collection, ["db:migrate"])
    assert not result.exception
    assert result.output.strip() == "Database migrated"

    result2 = runner.invoke(collection, ["cache:clear"])
    assert not result2.exception
    assert result2.output.strip() == "Cache cleared"


def test_command_collection_prefix_map_missing(runner):
    g1 = click.Group("g1")

    @g1.command("run")
    def run_cmd():
        click.echo("running")

    collection = click.CommandCollection(
        sources=[g1],
        prefix_map={"sys:": g1}
    )

    result = runner.invoke(collection, ["sys:nonexistent"])
    assert result.exit_code != 0
    assert "No such command 'sys:nonexistent'" in result.output


def test_command_collection_combined_aliases_and_prefix(runner):
    g1 = click.Group("g1")

    @g1.command("status")
    def status_cmd():
        click.echo("Status ok")

    collection = click.CommandCollection(
        sources=[g1],
        aliases={"st": "sys:status"},
        prefix_map={"sys:": g1}
    )

    result = runner.invoke(collection, ["st"])
    assert not result.exception
    assert result.output.strip() == "Status ok"

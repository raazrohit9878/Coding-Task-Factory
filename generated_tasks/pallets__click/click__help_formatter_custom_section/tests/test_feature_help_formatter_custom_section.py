import pytest
import click
from click.formatting import HelpFormatter


def test_help_formatter_custom_section_string():
    formatter = HelpFormatter(width=60)
    formatter.write_custom_section(
        "Environment Variables",
        "FOO  The foo variable controls the bar behavior in the application."
    )
    output = formatter.getvalue()
    assert "Environment Variables:" in output
    assert "FOO  The foo variable controls" in output


def test_help_formatter_custom_section_dl():
    formatter = HelpFormatter(width=60)
    formatter.write_custom_section(
        "Examples",
        [("cli run", "Run the application"), ("cli test", "Run tests suite")]
    )
    output = formatter.getvalue()
    assert "Examples:" in output
    assert "cli run" in output
    assert "Run the application" in output
    assert "cli test" in output


def test_help_formatter_custom_section_with_indentation():
    formatter = HelpFormatter(width=60)
    formatter.indent()
    formatter.write_custom_section(
        "Sub-section",
        "Indented description text paragraph here."
    )
    output = formatter.getvalue()
    lines = output.splitlines()
    assert lines[0] == "  Sub-section:"
    assert lines[1].startswith("    Indented")


def test_help_formatter_custom_section_multiline_string():
    formatter = HelpFormatter(width=60)
    formatter.write_custom_section(
        "Notes",
        "First paragraph.\n\nSecond paragraph with more details."
    )
    output = formatter.getvalue()
    assert "Notes:" in output
    assert "First paragraph." in output
    assert "Second paragraph with more details." in output


def test_help_formatter_custom_section_empty_dl():
    formatter = HelpFormatter(width=60)
    formatter.write_custom_section(
        "Empty Section",
        []
    )
    output = formatter.getvalue()
    assert "Empty Section:" in output


def test_help_formatter_custom_section_long_dl_rows():
    formatter = HelpFormatter(width=50)
    formatter.write_custom_section(
        "Configuration",
        [("--very-long-option-name-here", "This is an explanation that should wrap nicely across multiple lines in the formatter buffer.")]
    )
    output = formatter.getvalue()
    assert "Configuration:" in output
    assert "--very-long-option-name-here" in output
    assert "This is an" in output

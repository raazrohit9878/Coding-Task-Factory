# Task Specification: Add custom section rendering support to HelpFormatter

## Overview
Extend Click's `HelpFormatter` with a new `write_custom_section(self, heading: str, data: cabc.Iterable[tuple[str, str]] | str)` method in `src/click/formatting.py`. This allows developers to render arbitrary custom sections (such as environment variables, examples, or custom key-value pairs) in command help output, with automatic paragraph wrapping, definition list alignment, and correct indentation consistent with standard sections like Options and Arguments.

## Requirements
1. **Method Definition**: Add `write_custom_section` on `HelpFormatter`:
   ```python
   def write_custom_section(
       self, heading: str, data: cabc.Iterable[tuple[str, str]] | str
   ) -> None:
   ```
2. **Data Handling & Polymorphism**:
   - If `data` is a string (e.g., a multi-line paragraph or text description), write the section header followed by the text wrapped and indented using the current indentation level (leveraging `write_text` or `write_heading` / indentation context).
   - If `data` is an iterable of `(key, value)` pairs, format and write them as an option/definition list (leveraging `write_dl`), preceded by the section header.
   - If `data` is an empty iterable or collection, render only the section heading.
3. **Context and Structure**:
   - Each custom section should be preceded by a paragraph separator if needed and render its heading (e.g., `heading:`) followed by indented content.
   - Ensure backwards compatibility with existing formatting behavior. All existing Click tests must pass unmodified.

## Target Files
- `src/click/formatting.py`

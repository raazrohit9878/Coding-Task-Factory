# Task Slug: choice_case_insensitive_flag

## Feature Summary
Extend the `click.Choice` parameter type to support an optional `case_insensitive` keyword argument (defaulting to `False` for complete backwards compatibility). When `case_insensitive=True`, user inputs match any defined choice regardless of case differences, while ensuring the parsed and returned value retains the exact canonical casing defined in the choice list.

## Detailed Requirements & Behavior Rules
1. **Initialization**: `click.Choice` must accept an optional keyword argument `case_insensitive: bool = False` (in addition to the positional/keyword `choices` iterable). Attributes `case_sensitive` and `case_insensitive` must both be properly set on the `Choice` instance.
2. **Case-Insensitive Matching**: When `case_insensitive=True`, input matching against allowed choices is case-insensitive (e.g. input `"foo"` or `"FOO"` matches choice `"Foo"`).
3. **Canonical Casing Output**: The converted return value must be the original canonical element from the `choices` collection, preserving its exact casing.
4. **Error Handling & Help Messages**: 
   - Invalid choices must raise a `BadParameter` exception via `fail()`.
   - Error messages and help strings must list the choices appropriately and remain clear and descriptive.
5. **Backwards Compatibility**: When `case_insensitive=False` or omitted, strict case-sensitive matching behavior must be preserved without any regressions.

## Target Files
- `src/click/types.py`

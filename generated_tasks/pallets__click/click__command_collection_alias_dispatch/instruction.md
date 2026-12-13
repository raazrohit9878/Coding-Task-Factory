# Task Specification: CommandCollection Alias and Namespace Prefix Dispatch

## Subsystem
`core_commands`

## Difficulty
Medium

## Overview
Extend `click.CommandCollection` to support registering command aliases and automatic namespace/group prefix mapping across its source multi-commands. This allows parent `CommandCollection`s to resolve commands via custom alias dictionaries or prefix-scoped lookups without duplicating command definitions.

## Requirements

1. **`CommandCollection.__init__` Parameters**:  
   Update `CommandCollection.__init__` to accept two new optional keyword-only or positional parameters:
   - `aliases`: A mapping (dictionary or similar) from alias strings (`str`) to target command names (`str`). Defaults to `None` (or empty dictionary).
   - `prefix_map`: A mapping from prefix strings (`str`) to specific source multi-commands (`Group` instances) within the collection. Defaults to `None` (or empty dictionary).

2. **Alias Resolution**:  
   When `get_command(ctx, cmd_name)` fails to find a standard command or built-in command in the collection and its sources, it must check if `cmd_name` exists in `self.aliases`. If found, it should resolve and return the target command corresponding to the mapped target command name.

3. **Namespace/Group Prefix Mapping (`prefix_map`)**:  
   When `prefix_map` is configured on a `CommandCollection`, command lookup inspects the command name prefix (e.g. matching a prefix key or namespace separator such as `:` or `-`). When a command name matches a prefix in `prefix_map`, the search for that command is restricted or prioritized within the mapped source multi-command rather than searching all sources blindly.

4. **Backward Compatibility**:  
   Existing `CommandCollection` instances that do not specify `aliases` or `prefix_map` must continue to behave identically. All existing tests in `tests/test_commands.py` and related test suites must pass without modification.

## Public API Specifications
- `click.CommandCollection(name=None, sources=None, aliases=None, prefix_map=None, **kwargs)`
- `CommandCollection.aliases: dict[str, str]` (or mapping)
- `CommandCollection.prefix_map: dict[str, Group]` (or mapping)

# Task Slug: parser_custom_option_prefix_mapping

## Feature Summary
Add support for custom option prefix mapping and configuration in Click's option parser layer (`_OptionParser`). This allows commands to recognize alternative option prefixes (such as `/`, `+`, `!`, or multi-character prefixes like `++`) alongside standard `-` and `--` prefixes.

## Specification & Requirements
1. **`_OptionParser` initialization and configuration**:
   - Update `_OptionParser.__init__` to accept an optional parameter `prefix_mapping: cabc.Mapping[str, str] | None = None` and `opt_prefixes: cabc.Iterable[str] | None = None`.
   - Ensure `_OptionParser` can accept `prefix_mapping` (a dictionary mapping custom prefixes to standard prefixes or alternate forms) and/or `opt_prefixes` in its signature: `def __init__(self, ctx: Context | None = None, prefix_mapping: cabc.Mapping[str, str] | None = None, opt_prefixes: cabc.Iterable[str] | None = None) -> None`.
2. **Prefix Splitting & Normalization**:
   - When parsing options, if an argument starts with a custom prefix defined in `prefix_mapping` or `opt_prefixes`, it should be recognized as an option and correctly mapped or split.
   - Ensure that `_split_opt` and `_normalize_opt` handle custom prefix mappings correctly without breaking standard `-` and `--` prefix behaviors.
   - Help output, error messages, and existing tests must remain fully backward-compatible.

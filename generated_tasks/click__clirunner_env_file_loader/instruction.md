# Specification: Support Loading .env Files Automatically in CliRunner

## Feature Summary
Add support to `CliRunner` and its `invoke()` method to automatically parse and load environment variables from a specified `.env` file or dictionary path into the test execution environment.

## Behavioral Requirements
1. **Parameters Added**: 
   - `CliRunner.__init__` should accept an optional `env_file: str | os.PathLike[str] | None = None` parameter.
   - `CliRunner.invoke()` should accept an optional `env_file: str | os.PathLike[str] | None = None` parameter.
2. **Dotenv Parsing Rules**: 
   - Parse standard `.env` file formats where each line is in `KEY=VALUE` or `KEY="VALUE"` or `KEY='VALUE'` format.
   - Ignore empty lines and lines starting with `#` (comments).
   - Strip leading and trailing whitespace around keys and values. Remove surrounding single or double quotes from values if present.
3. **Precedence Hierarchy**:
   - Explicitly passed `env` keyword arguments to `invoke()` take highest precedence.
   - Environment variables loaded from `env_file` specified at invocation time take next precedence.
   - Environment variables loaded from `env_file` specified at `CliRunner` initialization take lower precedence.
   - Default runner environment or existing process environment acts as the fallback base.
4. **Error Handling**: 
   - If a specified `.env` file path does not exist or cannot be found, raise a `FileNotFoundError` (or a descriptive error inheriting from it / Click exception).
5. **Backward Compatibility**: 
   - All existing isolation, cleanup, and parameter signatures of `CliRunner` and `Result` must be fully maintained.

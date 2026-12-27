# PartiCraft Solver MCP

`python -m tianix_solver_mcp.server` exposes the independent public HTTP API to MCP clients.

`python -m tianix_solver_mcp.studio_mcp` adds the official client's confirmation workflow, asset registration and controlled scientific scripts. It requires the local Studio workflow bridge, but performs all geometry and numerical operations through the same SDK/public API.

Run `python -m pytest packages/solver-mcp/tests -q` with dependencies installed in an isolated interpreter; `TIANIX_TEST_PYTHON` explicitly selects the packaged interpreter for subprocess checks.

Studio also exposes `evaluate_numeric_expressions`, a pure in-memory calculator
for explicit arithmetic and comparisons. The ordinary MCP conversation identity
check still applies.

Supply numeric `bindings` and an ordered list of unique `{name, expression}`
entries. Successful earlier results may be referenced by later entries. Supported
operations are `+ - * / // % **`, comparisons, boolean `and/or/not`, constants
`pi/e/tau`, and the documented finite real math functions in the tool schema.
Trigonometric inputs use radians. Each result retains its expression and actual
number/boolean, or an explicit `{code,message}` error; a false comparison is a
successful arithmetic result. `partial_error` does not verify the failed
expression or its dependent expressions.

The interpreter uses IEEE754 binary64 with no implicit rounding tolerance or
unit conversion.
Requests are bounded to 64 bindings, 32 expressions, 512 characters per expression
and 8192 in total; expressions allow 256 AST nodes, depth 32, 4096 nodes per
request and absolute power exponents up to 1024. Attributes, indexing, imports,
arbitrary calls, strings, collections, assignment and executable code are not
supported. Math-domain, non-finite and division errors remain errors.

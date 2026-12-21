# Rattle Contracts

Review function signatures, `requires` clauses and `ensures` clauses in one Rattle file,
or compare two versions of a library. The reader accepts source files and
semicolon-terminated provider stubs like those in
[RattleBench](https://github.com/rattle-stack/rattlebench). It runs offline
on Python 3.11+ with no third-party runtime dependencies.

## Try a review

From the `contracts` directory, run these commands in order.

```sh
python3 rattle_contracts.py list examples/before.rt
python3 rattle_contracts.py show examples/before.rt reserve
python3 rattle_contracts.py diff examples/before.rt examples/provider.txt
python3 rattle_contracts.py diff examples/before.rt examples/after.rt
```

The first comparison exits 0. The source and the provider stub declare the
same two contracts. The last command exits 1 and prints the changed clauses
with line numbers from each file.

```text
--- examples/before.rt
+++ examples/after.rt
@@ reserve modified (requires, ensures) @@
-    4  requires room { used + extra ≤ 16 }
-    5  ensures exact { result ≡ used + extra }
+    4  requires room { used + extra ≤ 15 }
+    5  ensures lower { used + extra ≤ result }
+    6  ensures upper {
+    7      result ≤ used + extra + 1
+    8  }
```

For a caller, `used = 15` and `extra = 1` used to meet the input requirement.
They now exceed the limit. For `used = 4` and `extra = 2`, both versions accept
the input. The new guarantees allow a return of 7, even though the example
implementation still returns 6. These are review observations. The tool
reports syntax changes and makes no judgment about compatibility or proof success.

## Commands

To install the console command in an active virtual environment, run
`python3 -m pip install .` here. You can also use `python3 rattle_contracts.py`
in place of `rattle-contracts` without installing anything.

| Command | Output |
| --- | --- |
| `rattle-contracts list FILE` | One summary per function in source order, including its location, signature, clause counts and stub marker |
| `rattle-contracts show FILE NAME` | A standalone review stub containing the crate attribute, ghost imports, and original function header followed by `;` |
| `rattle-contracts diff OLD NEW` | Added, removed and modified functions, sorted by name, with changed headers and clauses |

Add `--public` to include only `pub fn` declarations. By default private
functions are included. A visibility change appears as an addition or removal
when using `--public`. Each input is parsed in full before filtering. Use `-`
for one UTF-8 input from stdin.

```sh
rattle-contracts show examples/after.rt reserve | rattle-contracts list -
rattle-contracts list examples/provider.txt --public --json
rattle-contracts diff --json examples/before.rt examples/after.rt
```

| Exit | Meaning |
| --- | --- |
| 0 | Successful list or show, or no detected changes in a diff |
| 1 | Diff found at least one syntactic change |
| 2 | Invalid arguments, unreadable input, unsupported declaration syntax or missing function |

Errors go to stderr, with a path, line and column for parse errors. There is
no partial report when parsing fails.

## Review a floating-point declaration

Version 0.2.0 reads the floating-point signatures and ghost imports used by
RattleStack Core's math library. This example runs without a Core checkout.

```sh
python3 rattle_contracts.py show - sample <<'RATTLE' | python3 rattle_contracts.py list -
#![total]
use core::num::MaybeNan;
ghost { from Example.Float use canonical, single };
pub fn sample(x: MaybeNan<f32>) -> MaybeNan<f32>
    ensures same { canonical single result ≡ canonical single x }
{ x }
RATTLE
```

`show` includes `#![total]` and the ghost import before the function so the
reader can recover the same declarations when it reads the stub. A file with
several stubs needs just one shared preamble at its beginning. Ordinary `use`
imports are omitted. A review stub can refer to names whose definitions are
unavailable, and the reader performs no name resolution.

## What the diff compares

Functions match by exact name within one file on each side. A rename produces
a removal and an addition. The comparison tracks visibility, ordered attributes,
parameter names and types, return type, clause kinds, labels, order and expression
tokens. It preserves repeated unnamed clauses. Rewriting `x + y` as `y + x`
counts as a change.

The leading crate attribute and ordered ghost imports are part of every
function's contract context. Changing a ghost module, its imported names or
their order flags every selected function, including those that may never
use the changed names. A change to `#![total]` is reported separately from
one to a function's `#[total]` attribute.

The comparison ignores implementation bodies, the distinction between a stub
and a definition, function order, ordinary `use` imports, comments, layout and trailing commas
in parameter lists and multi-element tuple types. Whitespace that splits a token
still matters. Changing an imported definition, including a ghost definition,
can affect callers even when the diff is empty. Check the corresponding
dependencies and proofs separately.

## JSON and Python

`--json` emits a `rattle-contracts/1` object. Every report includes `command`,
`public` and `count`. List and show include `path` and `functions`. Diff includes
`old` and `new` paths, an `import_scope` explanation and a `changes` array.
Each change has `name`, `kind`
(`added`, `removed` or `modified`), changed `fields`, and full `before` and
`after` records. An absent side is JSON `null`.

A function contains `name`, `signature`, ordered `clauses`, `stub`, `text`,
`span` and the arrays `crate_attributes` and `ghost_imports`. Each crate
attribute has a `name`, and each ghost import has a `module` and ordered
`names`. Signatures include `public`, `attributes`, `parameters` with `name` and
`type`, and `return_type`. A missing return annotation is `null`. Each clause
contains `kind`, optional `label` and the `expression` inside its braces with
only outer whitespace trimmed.

Crate attributes, ghost imports, functions, signatures and clauses retain the
original `text` and `span`.
A function spans the first attribute or declaration keyword through the last
clause or signature token. The file preamble, body and terminating semicolon
are excluded. Use `function.as_stub()` to include the contract context and `;`.
Comments inside this range are preserved. Start and end positions have one-based
`line` and `column` and a zero-based Unicode code point `offset`. The end is
exclusive. Tabs count as one character, and CRLF is preserved.

```python
from pathlib import Path
from rattle_contracts import compare, parse

source = Path("examples/before.rt").read_bytes().decode("utf-8")
old = parse(source, "examples/before.rt")
new = parse(Path("examples/after.rt").read_text(encoding="utf-8"))
for change in compare(old, new):
    print(change.name, change.fields)

clause = old[0].clauses[0]
assert source[clause.span.start.offset:clause.span.end.offset] == clause.text
assert parse(old[0].as_stub()) == (old[0],)
```

## Read complete source files

The default reader accepts a small subset and rejects everything else. Add
`--whole-file` for ordinary crates. It reads methods, generics, lifetimes,
modules, macros and every kind of contract clause, including `total_if`,
`panics_only_if`, `canceled`, `spec`, ghost parameters and starred clauses.

```sh
rattle-contracts list --whole-file src/lib.rt
rattle-contracts diff --whole-file old.rt new.rt
```

Methods are named after their block, as in `impl<T> Stack<T>::push`. A repeated
name gets a number, as in `same #2`. A diff also lists changed structs, traits,
imports, macros and crate marks, because a ghost field or an import can alter
what a clause means. Those need a review by hand.

Types and clauses are compared as text. Contracts on closures and nested
functions inside a body are not compared, and each diff says so. `show` prints
a method without its `impl` block, so its stub is for reading only.

## Show contract changes on pull requests

Add this workflow to a Rattle repository. It writes the changed contracts to the
job summary. It needs no compiler, secrets or write access.

```yaml
name: Contracts
on: pull_request
permissions:
  contents: read
jobs:
  diff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: rattle-stack/tools@main
```

Pin a commit in place of `main` if you want fixed behavior. By default the job
passes and leaves the decision to a reviewer. Set `fail-on-change: true` to fail
it if a contract changed or a file could not be read.

## Supported subset without `--whole-file`

- One or more top-level functions, with simple `use` paths or grouped imports,
  ASCII names, optional `pub`, simple attributes like `#[total]`, named typed
  parameters, path types, tuple types and optional return annotations.
- One optional `#![total]` at the start of the file. Ghost imports must precede
  functions and have the form `ghost { from Module.Path use a, b };`. The
  module path has one or more identifiers. Imported names must be explicit
  and unique across ghost imports. No aliases, wildcards or other ghost code
  are supported.
- `MaybeNan<f32>` and `MaybeNan<f64>` in parameter and return types, including
  tuple elements. Both accept the explicit `core::num::` prefix.
- Named or unnamed, possibly multiline `requires` and `ensures` clauses, followed
  by a balanced body or `;`. A missing terminator is an error. The reader handles
  `//` comments, nested `/* ... */` comments and quoted literals.
- Unsupported items such as modules, other generics, methods and conditional attributes
  cause an error. Empty inputs, bare body fragments, duplicate functions,
  duplicate labels of the same kind, empty clauses and unmatched delimiters
  also cause errors.

The reader checks declaration structure and balanced delimiters. It treats
clause expressions and bodies as opaque token sequences. It does not resolve
names, interpret AnTT, validate every possible syntax error, execute input or
run the Rattle compiler. Use the compiler to check actual programs and proofs.

Run `python3 -m unittest discover -v` from this directory to test the parser,
the comparison rules and the command-line interface. The tests are self-contained.

## License

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for
repository attribution.

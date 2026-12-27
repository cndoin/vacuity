# vacuity

**Tests that pass no matter what your code does still look green.**

I pointed this at a test suite with 68 passing tests and a 10/10 green CI matrix.
It found **9 behaviours nothing tested** — every one of them a boundary condition:

```
SURVIVED  photonring/kerr.py:178    <=  ->  <     compute_ladder(...) 
SURVIVED  photonring/kerr.py:180    or  ->  and   
SURVIVED  photonring/lens.py:65     <=  ->  <   
SURVIVED  photonring/lens.py:74     <=  ->  <   
SURVIVED  photonring/metric.py:130  <=  ->  <   

21 mutations, 9 survived, 57.1% caught
```

Read that as: change `<=` to `<` in the source, run the whole suite, and **every
test still passes**. The suite is green and those lines are unchecked.

That is not a coverage problem. Coverage said 100%.

```
git clone https://github.com/cndoin/vacuity && cd vacuity
python -m vacuity scan .    # static, instant, no dependencies, no execution
python -m vacuity verify .  # mutation testing: change the code, run the tests
```

Nothing to install for the above — `python -m vacuity` runs straight from the clone.
To get the `vacuity` command on your PATH instead:

```
pip install -e .            # from the clone; installs the CLI entry point
vacuity scan .
```

> Not on PyPI yet, so `pip install vacuity` does not work. Use one of the two forms above.
> Publishing it is a manual, version-confirmed step — see [RELEASING.md](RELEASING.md).

---

## The four ways a test cannot fail

All four produce the same green badge.

### 1. Tautology — both sides are the same expression

```python
assert square(3) == square(3)          # passes for any square()
```

Less obvious, and more common in generated code:

```python
result = area(2, 3)
assert result == area(2, 3)            # the variable is not an independent value
```

vacuity resolves the variable back to its defining expression, so both forms are
caught. It does **not** fire on:

```python
assert decode(encode(7)) == 7          # different expressions, real check
```

### 2. No assertion

```python
def test_compute():
    compute(10)                        # calls it, checks nothing
```

Reported as `INFO`, not an error — a smoke test that only proves the code does not
raise is a legitimate test. Making that an error would train people to ignore the
tool.

### 3. Unreachable assertion

```python
def test_thing():
    value = compute(10)
    return value
    assert value == 42                 # never executes
```

### 4. Swallowed failure

```python
try:
    assert compute(1) == 2
except Exception:
    pass                               # discards exactly the failure
```

Plus `@skip` / `@xfail` / runtime skips, which are the same idea declared openly.

---

## Why this exists

Mutation testing is the ground truth and it has been around for decades:
[stryker](https://github.com/stryker-mutator/stryker-js),
[mutmut](https://github.com/boxed/mutmut),
[cosmic-ray](https://github.com/sixty-north/cosmic-ray),
[pitest](https://github.com/hcoles/pitest).

Two things stop people running it:

**It is slow.** Those tools run your suite once per mutant. On a real project that
is hours, so it lives in a nightly job nobody reads.

**It does not tell you which test is the problem.** A mutation score is a number.
The question people actually have is narrower: *which of my tests is doing nothing,
and why?*

vacuity addresses both. `vacuity scan` is static — it finds the four shapes above
in milliseconds, with no dependencies, on code you cannot even run. `vacuity
verify` is the honest version, and it is scoped so the output answers "what is
untested" rather than "what is my score".

## What it does not do

- **It cannot know that `assert result == 42` is wrong.** Only that it is not
  structurally vacuous. Detecting a wrong expected value requires changing the
  code and observing the test, which is `verify`, not `scan`.
- **It does not measure coverage.** Coverage and vacuity are orthogonal. The
  `<=`→`<` findings above were on lines that were executed and covered.
- **`verify` is not a full mutation-testing framework.** Three operator families, one file
  at a time, no test-to-mutant mapping optimisation. It is sized for "run it on a
  package before you publish", not for a monorepo CI gate.

## The mutation operators

Deliberately few. An exhaustive operator set makes the tool too slow to run.

| operator | example |
|---|---|
| `constant` | `x + 2` → `x + 3` |
| `compare` | `a < b` → `a <= b` |
| `boolean` | `a and b` → `a or b` |

**Only code inside function bodies is mutated.** Module-level constants and
function default arguments are deliberately skipped. The first version of this
tool mutated them, and produced a 40%-caught score that was mostly
`M_DEFAULT = 1.0` and `width=900` repeated across modules — technically true,
practically worthless, and it buried the real findings.

Mutation locations are matched against full Python tokens at their AST source
coordinates. A comparison or boolean operator is located between its adjacent
operands, not by searching inside their strings. Numeric mutations replace the
entire literal (including forms such as `1_000` and `0x10`), and candidates
that cannot be located exactly or parsed are skipped.

## Safety

`verify` rewrites your source files. That is a serious thing for a tool to do, so:

- each `verify` (including recovery and dry-run) first acquires a non-blocking
  OS lock for its selected project root. A second verifier or unavailable
  locking fails closed before accessing the recovery journal or mutating source.
  The empty `.vacuity.lock` file remains between runs; the OS releases the lock
  on process exit. Ignore it in version control and do not remove it while a
  verifier may be running.
- every mutation is **journalled to disk and fsynced before it is applied**
- original bytes (including CRLF, LF, UTF-8 BOM and Latin-1) are preserved,
  hashed and verified when recovering; invalid journals are retained
- unsupported or non-round-tripping encodings are skipped with an incomplete
  verification result instead of replacing characters or rewriting source
- journal recovery validates all paths against the selected project before any
  restoration; linked or non-regular source files and outside paths are refused.
  The journal is retained on rejection.
- before mutation and restoration, current bytes are checked against the
  original and exact intended mutant respectively. An unexpected change,
  missing file, or partial write stops verification without a score, retains
  the recovery journal, and does not overwrite the current file
- on a timeout or Ctrl-C handled by the verifier, its direct pytest process is
  terminated and reaped before the source is restored and the project lock is
  released (if the file still contains the exact expected mutant). This does
  not terminate arbitrary descendant processes.
- a killed run leaves a journal; the next run restores an exact known mutant
  before doing anything else and refuses a conflicting edit. Hard-killing the
  verifier itself can bypass child cleanup; ensure its test subprocesses have
  stopped before starting recovery.
- `--dry-run` lists what would be mutated without applying new mutations
  (pending recovery still runs first)

Run against a private working copy without concurrent source or filesystem
changes. The lock coordinates cooperating versions of vacuity using the same
selected root; it does not protect overlapping roots, editors, other tools,
or filesystems without reliable cross-process locking. Path validation and
byte checks are fail-closed checks, not an atomic filesystem sandbox against
a process replacing path components during verification.

Old journals without an intended-mutant checksum retain legacy recovery
behavior; they cannot distinguish an external edit from a mutant. Old text-only
journals also cannot recover original bytes already lost by older versions'
newline/encoding conversion. If recovery reports a conflict, keep the journal
and current source separately and reconcile them manually before rerunning.

The journal mechanism exists because I wrote a mutation tool that got killed
mid-run and left a source file corrupted. That is a real failure mode, not a
theoretical one.

## Usage

```bash
# static scan — no dependencies, no execution
vacuity scan .
vacuity scan tests/ --json
vacuity scan . --min-severity warning
vacuity scan . --allow NO_ASSERTION       # you have decided smoke tests are fine

# mutation testing — needs pytest in the target environment
vacuity verify . --dry-run                # what would be mutated
vacuity verify . --target tests --max-per-file 5
vacuity verify . --timeout 120 --all-py   # include files no test imports
```

By default candidate selection follows a static local import graph from the
chosen `--target` test directory or file (a pytest node ID uses its containing
file). It follows package initializers, relative imports, re-exports and simple
literal dynamic imports, including conventional src-layout packages and
ancestor conftests. It is a conservative approximation, not runtime coverage:
conditional imports and duplicate module names can retain extra candidates,
and custom import mechanisms may not be visible. Undecidable import scopes keep
all candidate source files, and `--all-py` explicitly disables pruning.
Conventional top-level `tests/`, `test/` and `specs/` trees (including their
helpers and fixtures) remain fixed while their imports are followed. For
custom pytest collectors or colocated tests, specify the test file/node ID
explicitly so it is not treated as a source file.

Exit codes: `0` clean, `1` findings worth failing on, `2` could not run.

Before changing any source, `verify` runs the unmodified suite against the same
pytest target and timeout used for mutations. An already failing suite, a target
with no collected tests, or a timeout stops verification with exit `2` and no
mutation score. Otherwise an unrelated pre-existing failure could make every
mutation look caught. `--dry-run` does not run this baseline.

After a green baseline, only a mutation run with pytest exit `1` counts as
caught; exit `0` means it survived. All other exit codes are inconclusive,
including collection errors, interrupted or timed-out runs, and infrastructure
failures (see [pytest exit codes](https://docs.pytest.org/en/stable/reference/exit-codes.html)).
Verification reports counts for caught, survived and inconclusive mutations. If
any are inconclusive it returns exit `2`, even if other mutations survived, and
does not report a percentage. Use `--verbose` to inspect the test output. Source
restoration and journalling still apply to every attempted mutation.

On Python 3.8+, each baseline or mutation run uses a fresh temporary
[bytecode cache prefix](https://docs.python.org/3/library/sys.html#sys.pycache_prefix)
with bytecode writing disabled. For normal Python source-module imports, existing
source-tree and caller-specified caches are bypassed; the runner removes only
its own temporary directories. This prevents a same-size, same-timestamp
mutation from accidentally testing cached original code. Custom import loaders
and sourceless modules are outside this guarantee.

In CI:

```yaml
- run: pip install -e .
- run: vacuity scan . --min-severity warning

# optional, slower
- run: pip install -e '.[verify]'
- run: vacuity verify . --max-per-file 3
```

GitHub Actions annotations:

```bash
vacuity scan . --github
```

## Install

```bash
git clone https://github.com/cndoin/vacuity && cd vacuity
pip install -e .                     # scan only, zero runtime dependencies
pip install -e '.[verify]'           # adds pytest for the mutation pass
```

Python 3.8+. Standard library only, enforced by CI.

## Every finding this tool reports, it reports on itself

The suite has 51 tests, and its main job is proving the detectors can fail:

- **each detector is tested against a fixture that must be flagged and one that
  must not.** A detector that fires on everything is as useless as one that fires
  on nothing, and the paired fixtures are what tell the two apart.
- `TestSelfScan` runs vacuity on vacuity's own tests and requires zero errors.
- Ten clean fixtures (literal comparisons, round-trip encodes, assertions in
  `except` handlers that re-raise, assertions inside nested functions, helper
  functions that assert) must produce **no** findings above `INFO`.

Three real bugs were found this way while building it, and the details are in the
tests:

- the unreachable detector never checked the function's own body, so it missed
  `return` followed by `assert` — the simplest case of the whole detector
- `visit_Module` was written to skip module constants and did not, because a
  discarded mutation list was still being appended to
- mutating default arguments buried the real findings

## License

MIT.

# byond-dreamchecker

Standalone, zero-dependency Python runner and baseline ratchet for the pinned
[SpacemanDMM](https://github.com/SpaceManiac/SpacemanDMM) `dreamchecker` static analyzer.
Works with any BYOND project without installing BYOND.

## Usage

### 1. As a git submodule (direct or nested via `civ13-core`)

```bash
git submodule add https://github.com/valzargaming/byond-dreamchecker.git tools/dreamchecker
```

If consumed transitively through a parent submodule (such as `civ13-core` at `core/`),
initialize recursively (`git submodule update --init --recursive` and `submodules: recursive` in GitHub Actions).

### 2. Strict zero-diagnostics mode

Auto-detects the `.dme` from `SpacemanDMM.toml` or a single root `*.dme`:

```bash
python3 tools/dreamchecker/dreamchecker_lint.py lint --mode zero
```

### 3. Baseline ratchet mode (for existing codebases)

```bash
# Record initial baseline
python3 tools/dreamchecker/dreamchecker_lint.py lint \
  --baseline tools/lint/dreamchecker_baseline.json --write

# Gate CI on zero regressions (and optionally 0 error-severity diagnostics)
python3 tools/dreamchecker/dreamchecker_lint.py lint \
  --baseline tools/lint/dreamchecker_baseline.json --max-errors 0
```

### 4. As a GitHub Action (without a submodule)

```yaml
- uses: valzargaming/byond-dreamchecker@<commit-sha>
  with:
    mode: zero
```

# Contributing to reproflow

Thanks for your interest. Bug reports, documentation fixes, new framework profiles, language
plugins and core changes are all welcome. Please open an issue first for larger changes, so we can
agree on the approach before you spend time on it.

reproflow is a research prototype maintained on a best-effort basis: reviews and answers may take a
while, and depend on the maintainers' current projects. Thanks for your patience.

By contributing, you agree that your contribution is licensed under the Apache License 2.0
(section 5 of [LICENSE](LICENSE)).

## The repository

| directory | what | language |
|---|---|---|
| [reproflow/](reproflow) | the core: compile, run, record, replay, containers, services | Go |
| [rf-py/](rf-py) | the Python plugin `rfpy` (reads `pyproject.toml` and the lock, writes the spec and the Nix flake) | Python |
| [rf-py/sdk/](rf-py/sdk) | `rf-py-sdk`, the library node code imports (`import reproflow as rf`): profiles, runtime report | Python |
| [reprobench/](reprobench) | experiments: runs projects under varied conditions through reproflow and compares the results | Python |
| [docs/](docs) | the documentation site: the tour, guides, design documents, CLI reference | Markdown |

**Architecture boundaries.** The core is language-, framework- and vendor-agnostic: it knows
nodes, artifacts, bindings and runlogs, not Python or PyTorch ([how it works](docs/overview.md#how-it-works),
[core and plugin contract](docs/reference/plugin-contract.md)). Language knowledge belongs in a
plugin (rf-py for Python), framework knowledge in the plugin's profiles
([rf-py/src/rfpy/profiles.py](rf-py/src/rfpy/profiles.py) for the environment,
[rf-py/sdk/src/reproflow/runtime.py](rf-py/sdk/src/reproflow/runtime.py) for in-process actions).
reprobench stays language-agnostic too: it drives projects through reproflow. Compatibility with
older specs lives in one place, `reproflow/internal/spec/legacy.go`. Please keep changes on the
right side of these lines; a PR that teaches the core about a framework will be asked to move.

**Defaults and opt-outs.** reproflow defaults to the stronger reproducibility setting and always
offers a cheap, explicit opt-out that is recorded in the runlog. New features should follow that
pattern.

## Development setup

You need Linux (x86_64), [Nix](https://nixos.org/download) with flakes enabled, Go (≥ 1.24) for
the core, Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/) for rf-py and reprobench. Docker is
needed only for container features (`ship`, `sail`).

```bash
nix build ./reproflow -o .tools/reproflow        # the core
nix build ./rf-py -o .tools/rfpy                  # the Python plugin
export PATH=$PWD/.tools/reproflow/bin:$PWD/.tools/rfpy/bin:$PATH
./dev.sh --update-local-pypi && ./dev.sh --start-local-pypi &   # the SDK index (below)
```

reproflow finds plugins on `PATH` (executables named `reproflow-plugin-*`; rf-py's build provides
`reproflow-plugin-python`) or through `RF_PLUGINS` (plugin commands separated by `;`). A new
language plugin implements the [plugin contract](docs/reference/plugin-contract.md#language-plugins).

### The local package index (extending rf-py and the SDK)

`rf-py-sdk` is served from a local index in [local/pypi](local/pypi) until it is published, and
the same index is how you test SDK changes before a release: change the code in `rf-py/sdk`,
**bump its version**, run `./dev.sh --update-local-pypi`, and lock it in a test project with
`rfpy addon add reproflow` (`RFPY_SDK_INDEX` points at another index). A rebuilt wheel with the
same version but different content breaks every `uv.lock` that pinned the old one.

## Tests

```bash
uvx ruff@0.14.7 check .                                                       # Python lint (ruff.toml)
(cd reproflow && go vet ./... && go run honnef.co/go/tools/cmd/staticcheck@v0.8.2 ./... && go test ./...)
(cd rf-py && uv run --with pytest python -m pytest tests)
(cd reprobench && PYTHONPATH=src uv run --no-project --with pytest python -m pytest tests)
python3 rf-py/tests/examples/run_examples.py --rfpy .tools/rfpy/bin/rfpy     # examples vs. stored references
python3 ci/e2e.py --set core                                                 # the tested range, end to end
python3 ci/shapes.py                                                         # project shapes: layouts, CLIs, Python versions
```

- **Example references.** Every example's README has a "Set up" block; `run_examples.py` runs it
  in a fresh copy and compares the compiled `reproflow.spec.json` and `flake.nix` with
  `rf-py/tests/examples/expected/`. If your change alters them on purpose, regenerate with
  `--update` and explain the difference in the PR.
- **End to end.** [ci/e2e.py](ci/e2e.py) runs the supported scenarios ([Supported](docs/overview.md#supported-tested-in-001)) through
  check, compile, run, replay, ship and sail. CI runs it nightly; run it locally before changes to
  the core or the flake templates.
- **Project shapes.** [ci/shapes.py](ci/shapes.py) onboards minimal projects the way users
  structure them (flat and src layouts, scripts, monorepo subdirectories, click and argparse CLIs,
  Python 3.10 to 3.14, dependency groups, environment configuration, multiprocessing, downloads)
  and checks that each runs and replays identically, or is refused with a clear message. Add a shape
  when you meet a project structure that broke.
- New behaviour comes with a test: Go table tests next to the code, pytest in `rf-py/tests`, and
  for user-facing flows an example or an e2e scenario.

## Documentation

The documentation site is built with [MkDocs](https://www.mkdocs.org/) and the Material theme from
`mkdocs.yml` and `docs/`; the pinned version is in [docs/requirements.txt](docs/requirements.txt).
CI builds it with `--strict` (a broken link or anchor fails) and deploys `main` to GitHub Pages.

```bash
uv run --no-project --with-requirements docs/requirements.txt mkdocs serve     # preview at http://127.0.0.1:8000/
uv run --no-project --with-requirements docs/requirements.txt mkdocs build --strict -d .tmp/site
bash docs/gen-cli-reference.sh            # regenerate docs/reference/cli-*.md from the tools' help
```

- Pages link to each other and to repository files with ordinary relative links, so they also read
  well on the repository host. [docs/mkdocs_hooks.py](docs/mkdocs_hooks.py) turns links to files
  outside `docs/` (example sources, scripts) into links to the repository, and includes the
  top-level community files (CONTRIBUTING, CHANGELOG, SECURITY, ...) through
  `<!-- include: PATH -->` stubs instead of copies.
- The site is the single place for documentation. The READMEs (top level, components, examples)
  stay short and link to it; the examples' "Set up" and "Run" blocks are parsed by the tests and
  stay in their READMEs.
- The CLI reference is generated: after changing a command or its help text, run
  `docs/gen-cli-reference.sh` (it uses `reproflow` and `rfpy` from `PATH`, or the builds in
  `.tools/`) and commit the result.
- A new page needs an entry in `nav` in `mkdocs.yml`.

## Pull requests

- Keep a PR to one topic; describe what changes for users.
- Code style: `gofmt` for Go; for Python, follow the surrounding code (type hints, small
  functions, docstrings that say why).
- Update the documentation the change affects (READMEs, `docs/`, the tour) and add a line to
  [CHANGELOG.md](CHANGELOG.md) under "Unreleased".
- Messages users see (CLI output, `check` findings) say what happened and what to do next.

## Reporting bugs

Please include the reproflow and rf-py versions, the command, its output, and if possible the
runlog (`reproflow show RUNLOG --json`; credentials are masked, but review it before sharing:
runlogs contain your environment and paths, network recordings contain requests and answers).
Security issues: see [SECURITY.md](SECURITY.md), not the public tracker.

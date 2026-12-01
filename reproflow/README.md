# reproflow (core)

The language-agnostic core, in Go: it reads a compiled project (`reproflow.spec.json` and
`flake.nix`, written by a language plugin such as [rf-py](../rf-py)) and runs, records, replays,
packages and serves its nodes. `cmd/reproflow/` is the command, `internal/` the packages (spec,
plugin contract, runlogs, artifacts, recording proxy, services, Nix invocation).

## Build and test

```bash
nix build ./reproflow -o .tools/reproflow       # all from the repository root: bin/reproflow
(cd reproflow && go vet ./... && go test ./...)   # or: nix shell nixpkgs#go -c go test ./...
python3 ci/e2e.py --set core                   # the tested range, end to end
```

## Documentation

- [Core and plugin contract](https://fraunhofer-iais.github.io/reproflow/reference/plugin-contract/): the derived files, the language
  plugin contract, the commands, the source layout.
- [reproflow CLI reference](https://fraunhofer-iais.github.io/reproflow/reference/cli-reproflow/), [tour](https://fraunhofer-iais.github.io/reproflow/tour/),
  [service nodes](https://fraunhofer-iais.github.io/reproflow/service_nodes/), [architecture](https://fraunhofer-iais.github.io/reproflow/reproflow_reprobench_architecture/).

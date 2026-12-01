# reprobench

Experiments on top of reproflow: `reprobench` runs a compiled project under varied conditions
(arguments, environment, dependency versions, services) through `reproflow run` and compares the
results. reprobench is experimental: its spec format may change. `src/` is the tool,
`examples/` holds experiment specs, `subjects/` the projects they run.

## Build and test

```bash
nix run ./reprobench#reprobench -- inspect reprobench/examples/rag_served_cpu.json   # from the repository root
(cd reprobench && PYTHONPATH=src uv run --no-project --with pytest python -m pytest tests)
```

## Documentation

- [reprobench guide](https://fraunhofer-iais.github.io/reproflow/guide/reprobench/): experiment specs, factors, examples, prepare and
  compare, services, provenance.
- [architecture](https://fraunhofer-iais.github.io/reproflow/architecture/): how reprobench and reproflow divide the work;
  [profile probes](subjects/profile-probes): what the profile probes measured.

# reprobench

Experiments on top of reproflow: `reprobench` runs a compiled project under varied conditions
(arguments, environment, dependency versions, services) through `reproflow run` and compares the
results. Status in 0.0.1: experimental (the spec format may change). `src/` is the tool,
`examples/` holds experiment specs, `subjects/` the projects they run.

## Build and test

```bash
nix run ./reprobench#reprobench -- inspect reprobench/examples/rag_served_cpu.json   # from the repository root
(cd reprobench && PYTHONPATH=src uv run --no-project --with pytest python -m pytest tests)
```

## Documentation

- [reprobench guide](https://fraunhofer-iais.github.io/reproflow/guide/reprobench/): experiment specs, factors, examples, prepare and
  compare, services, provenance.
- [reproflow and reprobench](https://fraunhofer-iais.github.io/reproflow/reproflow_reprobench_architecture/): the shared architecture;
  [profiles and verified results](https://fraunhofer-iais.github.io/reproflow/profile-results/): what the profile probes measured.

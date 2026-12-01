# scattertoy

torch + torch-scatter: packages without wheels, the Python check, torch C++/CUDA extensions built from source.

Tour: [part 4, packages built from source](../../../docs/tour/gpu.md#packages-built-from-source).

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy node add main --run scattertoy.main:main
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.

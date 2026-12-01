# hello

Hello world: a project without dependencies as one reproflow node.

Tour: [part 1](../../../docs/tour/hello.md), which builds a project like this one from scratch and explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
rfpy node add hello --run hello.main:main --summary "Say hello"
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#hello
reproflow run .#hello --env GREETING_STYLE=shout
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.

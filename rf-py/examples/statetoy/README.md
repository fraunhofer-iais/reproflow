# statetoy

A node that extends its own SQLite database every run: state (snapshots, --restore-state), content fingerprints (sqlite, probe), undeclared writes.

Tour: [part 7](../../../docs/tour/state.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init --with-scripts
rfpy artifact add notes --fingerprint sqlite --ignore notes.created_at
rfpy node update ingest --input notes=--db --output notes=--db
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow run .#ingest -- --db data/notes.db --batch 1
reproflow run .#ingest -- --db data/notes.db --batch 2
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.

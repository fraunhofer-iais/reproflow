# Part 7: Data that grows

**The situation.** A monitoring step adds every week's flagged cases to a database, and its report
depends on everything collected so far. Other examples are a vector index that is extended, an
answer cache, a checkpoint that training resumes from. The result of such a run depends on its
inputs and on what earlier runs left behind. Unless that **state** is recorded, a run can't be
explained or repeated: running it again starts from a different state.

**The project.** [statetoy](../../rf-py/examples/statetoy), an existing project: one entry point,
`ingest`, adds three notes per run to a SQLite database (`--db`, a batch number in `--batch`) and
prints how many it holds. Each note carries a timestamp.

## Set up

```bash
cp -r $RF_ROOT/rf-py/examples/statetoy $TOUR/statetoy && cd $TOUR/statetoy
git init -q && git add -A && git commit -qm "plain python project"
rfpy init --with-scripts                          # every [project.scripts] entry becomes a node (here: ingest)
rfpy artifact add notes --fingerprint sqlite --ignore notes.created_at
rfpy node update ingest --input notes=--db --output notes=--db
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
#   · INFO  nodes.ingest   notes is state (read and written): fingerprinted before and after each run,
#                          both snapshotted in the Nix store (snapshot = false to skip)
```

- An artifact a node both reads and writes is **state**, here the database `--db` names.
- `--fingerprint sqlite` hashes the database's content (its schema and every table's rows, sorted),
  not its bytes, which differ for the same content. `--ignore notes.created_at` leaves the timestamp
  column out, which would make every run look different. `--ignore` takes `table.column` names from
  the database's own schema (`sqlite3 data/notes.db .schema`).
- `rfpy init --with-scripts` adds nodes in the older form, whose interface is open (their bindings
  are their interface, other arguments are allowed and recorded). In a node declared with
  `rfpy node add`, the same state is one flag: `--updates notes=--db`.

## Run twice

```bash
reproflow run .#ingest -- --db data/notes.db --batch 1
#   notes=3
#   [reproflow]   state  notes   data/notes.db   sha256:f9b0dd49e4d2fa7a (sqlite)  from absent
reproflow run .#ingest -- --db data/notes.db --batch 2
#   notes=6
#   [reproflow]   state  notes   data/notes.db   sha256:0245e709c66b210a (sqlite)  from sha256:f9b0dd49e4d2fa7a
RL=$(reproflow runs --node ingest --last)         # run 2's runlog
reproflow show "$RL"                              # the state's fingerprint before and after
```

Each run records the state before and after, and stores a **snapshot** of both in the Nix store:
content-addressed and read-only, so an unchanged state is stored once. GC roots next to the runlog
(its directory's `gcroots/`) keep them from garbage collection until you delete them. For a large
state, `--no-snapshot` keeps fingerprints only.

## Replay from the recorded state

Replaying run 2 now would start from run 2's result, six notes, and add a third batch:

```bash
reproflow run "$RL"
#   WARNING: state notes: data/notes.db is sha256:0245e709… now, the replayed run started from sha256:f9b0dd49…;
#            --restore-state starts from the recorded state
#   … state notes … different_start_state vs. replayed run
```

`--restore-state` brings back the database as run 2 found it:

```bash
reproflow run "$RL" --restore-state
#   State notes: moved the current data/notes.db aside to data/notes.db.reproflow-replaced-20261028T145724Z
#   State notes: restored the state the replayed run started from (sha256:f9b0dd49e4d2fa7a)
#   notes=6
#   … state notes   data/notes.db   sha256:0245e709c66b210a (sqlite)  from sha256:f9b0dd49e4d2fa7a  identical vs. replayed run
```

The replay repeats batch 2 on the state run 2 started from and arrives at the same content. The
current database is moved aside, never deleted.

## When the bytes don't say what the content is

`sqlite` covers what keeps its data in SQLite: Chroma's metadata, LangChain's answer cache, MLflow,
Optuna. For formats whose bytes don't identify their content (a FAISS or HNSW index, a pickled
model), a **probe** does: a function of the project that takes the artifact's path and returns what
identifies the content. It runs in the node's environment, and its return value is hashed as
canonical JSON. statetoy has one, `src/statetoy/probes.py`:

```python
def notes(path: str) -> list[str]:
    """The notes' texts, sorted: neither row order nor timestamps."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return sorted(text for (text,) in db.execute("SELECT text FROM notes"))
```

```bash
rfpy artifact update notes --probe statetoy.probes:notes
reproflow compile --commit
nix run .#probe-notes -- data/notes.db            # what the fingerprint hashes
#   ["note 1-0","note 1-1","note 1-2","note 2-0","note 2-1","note 2-2"]
```

[Part 6](sklearn-pipeline.md) uses a probe for a pickled scikit-learn model.

## Undeclared writes

What a run writes outside its declared artifacts is reported, so state can't hide. To see it,
remove the declaration:

```bash
rfpy node update ingest --remove-input notes --remove-output notes
reproflow compile --commit && reproflow run .#ingest -- --db data/notes.db --batch 4
#   WARNING: the run wrote outside its declared artifacts: ./data/ (changed, 1 files, 8.2 KB) - declare them
#            (an output, or state if a later run reads them) so they are recorded
git reset -q --hard HEAD~1                        # back to the declared state (the commit before)
```

reproflow compares the working directory before and after each run (sizes and modification times)
and reports per top-level directory; the runlog keeps the list (`undeclared_writes`).

## State in a container

```bash
reproflow onboard
reproflow sail --node ingest -- --db data/notes.db --batch 3
```

A declared state outside the output directory is mounted read-write through its directory (here
`data/`), so the container extends the same database, and the runlog records its fingerprints
before and after, as on the host. A state directory outside the directory `sail` starts from gets a
warning.

A pipeline that builds on its own earlier results is no PARMA-light step: PARMA-light passes files
between the steps of one workflow run, so this part exports nothing.

## What you have now

- A node whose database is fingerprinted by content before and after every run, with snapshots of
  both.
- Replays that start from the recorded state and arrive at the same content.

Further reading: [`rfpy artifact add`](../reference/cli-rfpy.md#rfpy-artifact-add) (fingerprints,
`--ignore`, `--probe`, `--no-snapshot`).

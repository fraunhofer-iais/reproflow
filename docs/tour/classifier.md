# Part 2: A classifier and its evaluation

**The situation.** A testing body assesses a classifier it didn't build. The developer hands over
the training and evaluation code, a config file and a claim: "accuracy 0.95 on held-out data". The
assessor has to run both steps again, show later exactly what ran on which data, and confirm that
the result is the developer's, not an accident of one machine. At the end, the evaluation step
becomes a container for an assessment workflow in PARMA-light.

**The project.** [toyclf](../../rf-py/examples/toyclf), an existing plain Python project: a numpy
logistic regression with two entry points in `[project.scripts]`, `train` (reads
`configs/train.json`, writes `model.npy` and `train_metrics.json`) and `evaluate` (reads the model,
writes `eval_metrics.json`). Nothing in it knows about reproflow.

```bash
cp -r $RF_ROOT/rf-py/examples/toyclf $TOUR/toyclf && cd $TOUR/toyclf
git init -q && git add -A && git commit -qm "plain python project"
cat pyproject.toml                                # a normal uv project
rfpy init
#   found [project.scripts]; add them as nodes, e.g.:
#     rfpy node add train --run toyclf.train:main --profile seeded
#     rfpy node add evaluate --run toyclf.evaluate:main --profile seeded
```

## Declare the interfaces

Each node's interface in one line: the flags it takes, and what it reads and writes where.

```bash
rfpy node add train --seed-arg seed --arg epochs:int=200 --arg lr:float=0.1 \
    --reads train_config=--config \
    --writes model=--out-dir/model.npy --writes train_metrics=--out-dir/train_metrics.json
rfpy node arg train out-dir --required            # or one element at a time
rfpy node add evaluate --arg threshold:float=0.5 \
    --reads model=--model --writes eval_metrics=--out-dir/eval_metrics.json
```

`node add` takes the entry point from `[project.scripts]` (no `--run` needed) and writes the
interface tables:

```toml
[tool.reproflow.nodes.train.args]
epochs = { flag = "--epochs", type = "int", default = 200 }
lr = { flag = "--lr", type = "float", default = 0.1 }
seed = { flag = "--seed", type = "int", role = "seed" }
config = { flag = "--config", type = "file", reads = "train_config" }
out_dir = { flag = "--out-dir", type = "dir", writes = { model = "model.npy", train_metrics = "train_metrics.json" }, required = true }
```

- `--seed-arg seed`: the code reads its seed from its own `--seed` flag; reproflow's `--seed` goes
  there. Nothing is reserved: these are the node's own flags.
- `--reads train_config=--config`: the artifact `train_config` is the file `--config` names.
  `--writes model=--out-dir/model.npy`: `model` is `model.npy` in the directory `--out-dir` names.
  `env:VAR/file` would put it in a variable's directory, a plain path at a place fixed in the code.
- The direction is part of the declaration: `--reads` is fingerprinted before the run, `--writes`
  after it, `--updates` both (state, [part 7](state.md)).
- The artifacts weren't declared yet, so they were declared with a format guessed from the file
  name (implied artifacts): `.json` is compared as parsed JSON (`canonical_json`: key order and
  whitespace don't matter), `.npy` by its bytes (`sha256`).
- `model` connects the nodes: `train` writes it, `evaluate` reads it.

Declaring from the code is opt-in: `--args-from-code` reads the node's `argparse` calls and declares
the flags found there, as a starting point to review. `rfpy node update` changes only the options it
is given and shows the diff; `rfpy node remove` and `rfpy artifact update|remove` work the same way.

```bash
git add -A && git commit -qm reproflow
reproflow check                                   # interface closed: 5 flag(s) / 3 flag(s), 0 error(s)
reproflow compile --commit
```

## Run, inspect, replay

```bash
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/t3
#   [reproflow] Seed for node train: 3 from reproflow --seed (arg:--seed)
#   train_accuracy=0.9600 model=…/toyclf/out/t3/model.npy
#   [reproflow]   input  train_config     configs/train.json          sha256:f07e23da42d690b1 (sha256)
#   [reproflow]   output model            out/t3/model.npy            sha256:db56f281bc425fbf (sha256)
#   [reproflow]   output train_metrics    out/t3/train_metrics.json   sha256:feed1cbbc996b3c0 (canonical_json)
#   [reproflow] WARNING: the run wrote outside its declared artifacts: ./out/ (new, 1 files, 364 B) - declare them
#               (an output, or state if a later run reads them) so they are recorded
reproflow run .#evaluate -- --model out/t3/model.npy --out-dir out/t3
#   eval_accuracy=0.9500
#   [reproflow]   input  model            out/t3/model.npy            sha256:db56f281bc425fbf (sha256)   <- the model train wrote
#   [reproflow]   output eval_metrics     out/t3/eval_metrics.json    sha256:4619e3d1e0670a58 (canonical_json)
```

The **fingerprints** are content hashes. The same hash on `train`'s output and `evaluate`'s input
shows that the evaluation used exactly that model. The warning is about an **undeclared write**:
`train` also writes `runtime_probe.json`, which no artifact declares. reproflow compares the working
directory before and after each run and reports such files, grouped by top-level directory; we
declare it below, because it shows what a profile changes.

```bash
reproflow runs --node train                       # this node's runlogs
reproflow show --node train                       # the last one: every parameter and where it came from
#   parameters
#     --epochs           200                      default
#     --lr               0.1                      default
#     --seed             3                        argument [seed]
#     --config           configs/train.json       argument
#     --out-dir          out/t3                   argument
reproflow run .#train -- --out-dir out/x --epoch 5
#   error: the call doesn't match node train's interface (closed): undeclared: --epoch 5. …
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replay
#   [reproflow]   input  train_config     configs/train.json                    sha256:f07e23da42d690b1 (sha256)  identical vs. replayed run
#   [reproflow]   output model            out/replay/out/t3/model.npy           sha256:db56f281bc425fbf (sha256)  identical vs. replayed run
#   [reproflow]   output train_metrics    out/replay/out/t3/train_metrics.json  sha256:feed1cbbc996b3c0 (canonical_json)  identical vs. replayed run
```

The replay also checks the input: had `configs/train.json` changed since, it would say so. An
output that exists but wasn't rewritten is marked `stale`, a missing one `missing`.

Overrides are possible, and recorded: `reproflow run .#train --seed 3 --env OMP_NUM_THREADS=4 -- …`
is labelled `overridden`, and a value that overrides one the node's profile sets is flagged, since
in an assessment it changes the conditions.

## Profiles: control inside the process

So far the environment is pinned, but nothing inside the process is controlled: random generators,
thread counts, GPU kernels. toyclf's model happens not to depend on that, because the code seeds its
own generator from `--seed`. The probe file shows what else varies: it records the order of a Python
set, which depends on `PYTHONHASHSEED`, and Python picks that at random in every process unless
something fixes it. Declare it and replay:

```bash
rfpy node update train --writes runtime_probe=--out-dir/runtime_probe.json
git add -A && git commit -qm probe && reproflow compile --commit
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/q3
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replay-q3
#   [reproflow]   output model            out/replay-q3/out/q3/model.npy           sha256:db56f281bc425fbf (sha256)  identical vs. replayed run
#   [reproflow]   output runtime_probe    out/replay-q3/out/q3/runtime_probe.json  sha256:86fb408c3493ef3d (canonical_json)  differs vs. replayed run
#   [reproflow]   output train_metrics    out/replay-q3/out/q3/train_metrics.json  sha256:feed1cbbc996b3c0 (canonical_json)  identical vs. replayed run
```

Same conditions, and still one output differs: the code depends on something inside the process
that nothing controls. In a real project that is an unseeded generator, a set iterated in hash
order, or a threaded sum. A **profile** controls it, per node:

```bash
rfpy node update train --profile serial           # the strongest level
rfpy node update evaluate --profile seeded        # the weakest seeding level: costs nothing
rfpy addon add reproflow                          # rf-py-sdk, the runtime library: `import reproflow as rf`
```

A profile has two parts. **Environment variables** set before Python starts (`PYTHONHASHSEED`,
thread counts) are baked into the node by the flake. **In-process actions** (seeding every global
generator, the determinism switches of the frameworks) need a call in the code, from rf-py-sdk.
In `src/toyclf/train.py` and `src/toyclf/evaluate.py`:

```python
import reproflow as rf             # with the other imports
…
    args = parser.parse_args()
    rf.apply_profile()             # first thing after parsing the arguments
```

```bash
git add -A && git commit -qm profiles
reproflow check
#   · INFO  nodes.train      profile 'serial' over numpy (detected in uv.lock)
#   · INFO  nodes.evaluate   profile 'seeded' over numpy (detected in uv.lock)
#   ✓ OK    addons           rf-py-sdk 0.4.0 in the lock: runtime and decorators from reproflow
#   ✓ OK    nodes.train      main() calls apply_profile()
reproflow compile --commit
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/p3
#   [reproflow] In-process runtime report: applied
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replay-p3
#   [reproflow]   output model            out/replay-p3/out/p3/model.npy           sha256:db56f281bc425fbf (sha256)  identical vs. replayed run
#   [reproflow]   output runtime_probe    out/replay-p3/out/p3/runtime_probe.json  sha256:9dc4abc753c79447 (canonical_json)  identical vs. replayed run
#   [reproflow]   output train_metrics    out/replay-p3/out/p3/train_metrics.json  sha256:feed1cbbc996b3c0 (canonical_json)  identical vs. replayed run
```

`rfpy addon add reproflow` adds one dependency to the project, locked (until rf-py-sdk is on PyPI,
from the local index of [getting started](../getting-started.md#the-sdk-index)). `check` says which
frameworks the profile covers, detected in the lock (numpy here; also scikit-learn, torch,
TensorFlow, JAX and others). `--without-framework torch` leaves one out, `--with-framework NAME`
adds one the lock doesn't show, `--frameworks numpy,torch` replaces detection. The runlog's runtime
report lists every action `apply_profile()` took, applied, skipped or failed; `reproflow show`
summarises it (`profile  serial over numpy`, `in-process  applied`).

The **levels** are cumulative, and each costs only as much runtime as it needs:

| level | adds | holds |
|---|---|---|
| `none` | nothing | the baseline to compare against |
| `seeded` | every global generator and `PYTHONHASHSEED` seeded from the node's seed | same seed, same host: same result |
| `deterministic` | deterministic GPU kernels (CUDA/cuDNN, TensorFlow ops, XLA) | … including GPU runs |
| `serial` | one thread for all numerical libraries | … on hosts with any number of CPUs |

`evaluate` got `seeded` without declaring a seed: a seeding profile then reads it from the variable
`RF_SEED` (default 0), and `reproflow run --seed N` sets that.

The **thread count** is a separate setting, because it fixes a different cause: threaded sums are
split differently on hosts with different CPU counts.

```bash
rfpy node update evaluate --threads 8
#   +threads = 8    # "host" or N: a fixed thread count (identical on hosts with >= N CPUs)
```

Measured over 17 CPU and 5 GPU framework stacks ([verified results](../profile-results.md)): 8 fixed
threads give identical results on hosts with 8, 16 and 32 CPUs at about 2.4 times the time of a
32-thread matrix product, one thread (`serial`) costs about 15 times. Start weak, let
[reprobench](does-it-hold.md) show whether a result already holds, and strengthen only where it
doesn't.

## Prepare the evaluation for PARMA-light

[PARMA-light](https://github.com/fraunhofer-iais/parma_light) composes assessment steps (data
checks, predictions, metrics, robustness, a report) into workflows of containers. It passes files
only as mounts at fixed paths in the container, not as arguments. `evaluate` takes its files from
flags without defaults (`--model` and `--out-dir` are required in the code), so give both flags
default paths, in the code and in the interface:

```bash
sed -i -e 's|"--model", type=Path, required=True|"--model", type=Path, default=Path("in/model.npy")|' \
       -e 's|"--out-dir", type=Path, required=True|"--out-dir", type=Path, default=Path("out")|' src/toyclf/evaluate.py
rfpy node arg evaluate model --default in/model.npy
rfpy node arg evaluate out-dir --default out
```

PARMA-light starts an image's default entry point. Make `evaluate` the default node of the image
(the first node is the default otherwise) in `[tool.reproflow]`:

```toml
[tool.reproflow]
default = "evaluate"
```

```bash
git add -A && git commit -qm "evaluate for PARMA-light"
```

## The nodes in a container

```bash
reproflow onboard --commit
#   == onboarded
#     image        toyclf:0.1.0-daf250fc18c5  sha256:a2639ecf0f29
#     node         train      profile=reproflow/serial
#     node         evaluate   profile=reproflow/seeded
reproflow sail --node train --seed 3 -- --config configs/train.json --out-dir out/s3
#   train_accuracy=0.9600 model=/work/out/s3/model.npy
#   [reproflow]   input  train_config     configs/train.json          sha256:f07e23da42d690b1 (sha256)
#   [reproflow]   output model            out/s3/model.npy            sha256:db56f281bc425fbf (sha256)   <- the same model as on the host
reproflow sail --node evaluate -- --model out/s3/model.npy --out-dir out/s3
#   eval_accuracy=0.9500
reproflow runs                                    # container runs next to host runs (where: container)
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replay-s3   # replays in the same image
```

How a container run sees files. The container's working directory (`/work`) stands for the
directory `sail` is started from, as for a host run, so a relative path means the same in both:

- **The output directory** is always mounted: `out/` at `/work/out` by default;
  `--out HOST[:CONTAINER]` chooses another.
- **Declared artifacts outside it** are mounted too: an input as itself, read-only (here
  `configs/train.json`); a state or an output through its directory, read-write. An undeclared file
  outside these mounts is not visible in the container.
- **Lost writes are reported:** files a run writes outside the mounts end with the container. `sail`
  lists them, like undeclared writes in a host run, so they can be declared.
- **Caches:** the node's own cache is shared with host runs of the same environment; `--cold` uses
  an empty one.
- **Docker options:** `--gpus` is set for nodes that need a GPU, `/dev/shm` comes from the spec
  (`--shm-size` overrides), and `--docker-arg ARG` adds any other flag; it is recorded, and the run
  is labelled `overridden`.
- **Runlog and replay:** a container run's runlog adds the image reference and digest, every mount
  and the full `docker` command. Its replay uses the same image, mounts and flags, and refuses if the
  image or the spec changed (`--allow-changed-target` overrides).

## Export to PARMA-light

```bash
reproflow export parma
#   [reproflow] note: evaluate: input model is mounted at in/model.npy, the default of --model (PARMA-light doesn't pass file arguments)
#   [reproflow] note: evaluate: output eval_metrics is mounted at out/eval_metrics.json, the default of --out-dir (PARMA-light doesn't pass file arguments)
#   [reproflow] tagged toyclf:0.1.0-daf250fc18c5 -> toyclf:1 (sha256:a2639ecf0f29…)
```

```text
node {
    "name": "toyclf_evaluate",
    "image": { "name": "toyclf", "version": "1" },
    "input": {
        "model":     { "type": "file", "format": "any", "path_in_container": "/work/in/model.npy" },
        "seed":      { "type": "environment_var", "format": "str", "environment_var_in_container": "RF_SEED" },
        "threshold": { "type": "float", "format": "any", "command_line_parameter": "--threshold" }
    },
    "output": {
        "eval_metrics": { "type": "file", "format": "json", "path_in_container": "/work/out/eval_metrics.json" }
    }
};
```

(printed with one line per channel here; `--out FILE` writes it to a file.) The declaration is in
the syntax of PARMA-light's CLI and targets PARMA-light 2.1. It comes from the node's interface:

- files become mounts at their paths in the container (`path_in_container`);
- environment variables stay environment variables (the seed: `RF_SEED`);
- flags that carry values become `command_line_parameter` channels (`--threshold`).

The image keeps its spec-derived tag as its identity; the numeric tag (`toyclf:1`) is the alias
PARMA-light requires, and `export` checks first that the loaded image was built from the current
spec. What PARMA-light can't express is reported, and nothing is exported: a file named by a flag
without a default path, a switch (a flag without a value), data on streams, and any node except the
image's default one (`--with-entrypoint` emits a proposed `entrypoint` field instead).
`--spec-only` writes the declaration from the spec alone, without an image.

reproflow is optional for PARMA-light, which runs any image that follows its conventions. The
example [parmatoy](../../rf-py/examples/parmatoy) is written in them from the start: values from
environment variables, files at fixed paths under `/data` (`env:DATA_DIR/out/model.json` with
`DATA_DIR` defaulting to `/data`, so the same code runs on a host with `--env DATA_DIR=$PWD/data`).

## Also possible: nodes declared in the code

Instead of `pyproject.toml`, a node can be declared on its entry function with rf-py-sdk's
`@rf.node(...)` (with `rf.arg`, `rf.env`, `rf.path` for where artifacts are). The decorators do
nothing at run time; rfpy reads them from the source without importing it, so their arguments must
be literals. `pyproject.toml` wins key by key, and `reproflow explain` shows which declaration a
value came from ([rf-py-sdk](../reference/rf-py-sdk.md)).

## What you have now

- Two nodes with closed interfaces, connected by the artifact `model`, each with a profile.
- Runlogs that tie every metric to the exact model, config and environment that produced it, and
  replays that confirm them, on the host and in the image.
- A PARMA-light node declaration for the evaluation step.

Further reading: [node interface](../node_interface.md),
[profiles and verified results](../profile-results.md), [rf-py-sdk](../reference/rf-py-sdk.md).

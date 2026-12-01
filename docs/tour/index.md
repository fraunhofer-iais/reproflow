# A tour of reproflow

reproflow makes machine-learning runs reproducible: it pins a project's environment, records what
every run used, and replays a run from its record. This tour shows it in eleven parts. Each part
starts from a concrete situation, mostly from the assessment of AI systems, and takes one project
through the whole process:

1. set up a new project, or adopt an existing one;
2. declare its nodes and their interfaces (`rfpy node add …`);
3. `reproflow check` and `reproflow compile`;
4. run a node;
5. replay the run and get identical outputs;
6. the part's own topic;
7. the same node as a container (`reproflow onboard`);
8. where it fits, an export to [PARMA-light](https://github.com/fraunhofer-iais/parma_light).

The parts are self-contained: each one sets up its project from scratch, so you can read them in
any order. Part 1 explains the basic flow in most detail; later parts are shorter there and spend
their time on their topic.

## The parts

| part | situation | project | | what it covers |
|---|---|---|---|---|
| [1. Hello world](hello.md) | You want to see the whole process once, on something that can't go wrong | a greeting, written in the part | new | `init`, `node add`, closed interfaces, `check`, `compile`, `explain`, `run`, runlogs, `show`, replay, `--outputs-to`, hermetic runs and overrides, untracked sources and `--allow-stale`, `onboard`, `sail` |
| [2. A classifier and its evaluation](classifier.md) | An assessor receives a model's training and evaluation code and has to run both again | [toyclf](../../rf-py/examples/toyclf) (numpy) | existing | interfaces with files, implied artifacts, fingerprints, artifacts that connect nodes, undeclared writes, profiles and threads, `rf.apply_profile()`, container mounts and replay, `export parma` |
| [3. Training a PyTorch model](pytorch.md) | A training run on the CPU gives a different model every time | a small MLP, written in the part | new | `none` vs. `deterministic`, DataLoader seeding with `rf.dataloader_kwargs()`, the cost of each level, a fixed thread count |
| [4. On the GPU](gpu.md) | The same training on an NVIDIA GPU, in a container on another machine | [cudademo](../../rf-py/examples/cudademo) (torch + CUDA) | existing | the driver check, GPU options, deterministic kernels, `sail --gpus`, packages built from source |
| [5. Models and datasets from the Hugging Face Hub](huggingface.md) | "The model we assessed" has to mean one exact set of weights | [hftoy](../../rf-py/examples/hftoy) | existing | remote artifacts pinned by digest, `reproflow.lock.json`, Nix store or verified cache, offline runs, files from a URL, node caches and `--cold` |
| [6. A scikit-learn pipeline](sklearn-pipeline.md) | A text classifier's metrics change from run to run, and nobody knows why | [imdb](../../rf-py/examples/imdb) (pandas, scikit-learn) | existing | a two-node pipeline on a pinned dataset, a config file as input, unseeded vs. seeded code, the `probe` fingerprint for a pickled model |
| [7. Data that grows](state.md) | A node extends its own database with every run | [statetoy](../../rf-py/examples/statetoy) (SQLite) | existing | state, snapshots, `--restore-state`, the `sqlite` and `probe` fingerprints, a state in a container |
| [8. Calling an LLM API](llm-api.md) | An assessment asks a hosted LLM, whose answers change from day to day | [nettoy](../../rf-py/examples/nettoy) (openai, httpx, requests) | existing | network observation, recording and replay, credentials (masked, fingerprinted, placeholders), `record-missing`, env files |
| [9. A served model](served-model.md) | A provider serves a model; a client's results depend on it | [servedllm](../../rf-py/examples/servedllm) (llama.cpp) | existing | service nodes, `serve`, the identity document, `uses`, `resend`, the llama.cpp profile |
| [10. pip and Poetry projects](pip-poetry.md) | The project isn't managed with uv | [piptoy](../../rf-py/examples/piptoy), [poetrytoy](../../rf-py/examples/poetrytoy) | existing | `pylock.toml` and `poetry.lock` through lock adapters, stale-lock checks, `--keep-requirements` |
| [11. Does the result hold?](does-it-hold.md) | Two models are ranked: does the ranking survive another seed, thread count or library version? | [reprobench](../../reprobench) experiments | existing | experiment specs, factors, dependency variants, services as a factor, `reprobench run` and `compare` |

The PARMA-light export is shown in part 2, for an evaluation step; part 5 shows the declaration
for a classification on pinned data. The other parts say briefly why they leave it out (a training
run, a service, a stateful pipeline).

## Set up once

You need Linux on x86_64, [Nix](https://nixos.org/download) with flakes, git, Python 3.11 or newer
and [uv](https://docs.astral.sh/uv/); Docker for the container steps, an NVIDIA GPU for part 4.
[Getting started](../getting-started.md) builds the two tools and starts the package index
rf-py-sdk is served from until it is on PyPI. In the shell you use for the tour:

```bash
cd reproflow                                      # the repository, with the tools built
export PATH=$PWD/.tools/reproflow/bin:$PWD/.tools/rfpy/bin:$PATH
./dev.sh --start-local-pypi &                     # rf-py-sdk's index, for `rfpy addon add reproflow`
export RF_ROOT=$PWD TOUR=$HOME/rf-tour            # the examples are copied to $TOUR
mkdir -p $TOUR
```

Every part works in its own directory under `$TOUR`. A project is always a git repository,
because Nix flakes only see files git tracks. Parts that adopt an example copy it first, in its
plain state:

```bash
cp -r $RF_ROOT/rf-py/examples/toyclf $TOUR/toyclf && cd $TOUR/toyclf
git init -q && git add -A && git commit -qm "plain python project"
```

The example READMEs hold the same setup as a "Set up" block. rf-py's tests run these blocks, so
they stay current.

Outputs in the tour are shortened, and come from real runs on a Linux machine; versions, hashes,
paths and timings differ on yours. First builds take minutes (Nix closures, wheels, container
images); later runs hit the caches.

## What reproflow adds to a project

| kind | files | written by |
|---|---|---|
| **authored** | `pyproject.toml` (`[project]` and `[tool.reproflow.*]`), your code | you, helped by `rfpy init`, `rfpy node …`, `rfpy artifact …` |
| **resolved** | `uv.lock` (or `poetry.lock`, `pylock.toml`), `flake.lock`, `reproflow.lock.json` (remote artifacts) | uv (or Poetry, pip), Nix, `rfpy lock`; committed |
| **derived** | `reproflow.spec.json`, `flake.nix` | `reproflow compile`; committed, never edited |

reproflow writes nothing else into the project. Runlogs go to
`~/.local/state/reproflow/runs/<project>-<hash>/` (`RF_RUNLOG_DIR` moves them), caches to
`~/.cache/reproflow/`.

Two tools do the work. `reproflow` is the core: it knows no programming language, and compiles,
runs, records, replays, packages and serves nodes. `rfpy` is the Python plugin: it reads
`pyproject.toml`, the lock and the code, and writes the language-neutral spec and the Nix flake
([overview](../overview.md)). The code of a node never imports rfpy; when it needs anything from
reproflow at run time, it imports rf-py-sdk (`import reproflow as rf`).

## Presenting the tour

Two scripts in the repository prepare a live presentation, so it only hits caches:
`docs/tour-prepare.sh` builds the tools, copies the examples of parts 2, 7, 8 and 9 and of the
PARMA-light conventions (parmatoy) to `$TOUR` (`.tmp/rf-tour` in the repository) and runs them
once; `source docs/tour-env.sh` sets up the shell to present from (the tools as functions, `$TOUR`,
and `RF_RUNLOG_DIR` under `$TOUR`).

## Cleaning up

Everything the tour creates is in `$TOUR`, in the runlog directory, in the caches and in Docker:

```bash
rm -rf $TOUR
rm -rf ~/.local/state/reproflow/runs/{hello,toyclf,mlp,cudademo,hftoy,imdb,statetoy,nettoy,servedllm,piptoy,poetrytoy}-*
docker image ls --format '{{.Repository}}:{{.Tag}}' \
  | grep -E '^(hello|toyclf|mlp|cudademo|hftoy|imdb|statetoy|piptoy|poetrytoy):' | xargs -r docker image rm
chmod -R u+w ~/.cache/reproflow/artifacts && rm -rf ~/.cache/reproflow/artifacts   # verified cache (read-only files)
nix-collect-garbage                               # frees the builds no other GC root keeps
```

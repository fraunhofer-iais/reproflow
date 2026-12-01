# Node interface: channels, parameters, data

A node's spec describes what the code does and is expected to do: how it is called and what it
reads and writes. A node interacts with its caller through **channels**, and the spec declares
every element of every channel once.

| channel | what the node gets or gives | declared in |
|---|---|---|
| args | its command line: flags, each with a type | `[nodes.N.args]` |
| env | environment variables it reads | `[nodes.N.env]` |
| files | paths it reads or writes; the location comes from an arg, an env var or a fixed path | `reads` / `writes` / `updates` on an arg or env entry, or `[nodes.N.files]` |
| streams | stdin, stdout, stderr | `[nodes.N.streams]` |
| network | APIs and services it calls | `network`, `[nodes.N.uses]` |
| exit | its exit code | recorded (not declared) |

## Parameters and data

Args and env entries are **parameters**: values with a type (`str`, `int`, `float`, `bool`,
`path`, `file`, `dir`), an optional default, `required`, and a role (`seed`: reproflow's `--seed`
goes there; `secret`: masked in runlogs, never recorded as a value).

A **data item** (an artifact) always sits at a place:

- the value of a parameter: `config = { flag = "--config", type = "file", reads = "train_config" }`;
- a file inside a directory parameter: `out_dir = { flag = "--out-dir", type = "dir", writes = { model = "model.npy" } }`;
- a fixed path in the code: `[nodes.N.files] reads = { vocab = "assets/vocab.txt" }`;
- a stream: not supported yet. stdout and stderr are captured in the runlog, and `rfpy` refuses
  data on streams.

The direction is per data item: `reads` (fingerprinted before the run), `writes` (after it) or
`updates` (both: state, snapshotted). An artifact several nodes use is how nodes connect:
`model` is what `train` writes and `evaluate` reads.

## Closed and open interfaces

`interface = "closed"` (the default for nodes declared this way): the declaration is complete, and every call is checked against
the declaration before the run starts. An undeclared flag, a missing required one, or a value of
the wrong type stops the run with the reason. `interface = "open"`: extra arguments are allowed
and recorded (as the parameter `(extra)`). Nodes written in the older form (`inputs`, `outputs`,
`seed`, `options`) are open, and their bindings become their interface.

Every parameter's value goes into the runlog (`invocation.parameters`): given, default or unset,
and where it came from. `reproflow show` lists them.

## Example

```toml
[tool.reproflow.nodes.train]
run = "toyclf.train:main"
interface = "closed"

[tool.reproflow.nodes.train.args]
seed    = { flag = "--seed",    type = "int",   default = 0, role = "seed" }
epochs  = { flag = "--epochs",  type = "int",   default = 200 }
lr      = { flag = "--lr",      type = "float", default = 0.1 }
config  = { flag = "--config",  type = "file",  reads = "train_config" }
out_dir = { flag = "--out-dir", type = "dir",   required = true, writes = { model = "model.npy", train_metrics = "train_metrics.json" } }

[tool.reproflow.nodes.train.env]
# OPENAI_API_KEY = { role = "secret" }

[tool.reproflow.nodes.train.files]
# reads = { vocab = "assets/vocab.txt" }

[tool.reproflow.nodes.train.streams]
# stdout and stderr are captured in the runlog
```

## Authoring

Declared one by one by default; parsing the code is opt-in, because it can't be reliable across
all the ways projects build their command line.

One line (what `node add` takes):

```bash
rfpy node add train --seed-arg seed --arg epochs:int=200 --arg lr:float=0.1 \
    --reads train_config=--config --writes model=--out-dir/model.npy --writes train_metrics=--out-dir/train_metrics.json
```

- `--arg FLAG[:TYPE][!][=DEFAULT]` declares a flag, written without its dashes (`epochs:int=200`,
  `out-dir:dir!`; `!`: required; a short flag as `--arg=-n:int`);
  `--var NAME[:TYPE][=DEFAULT][!]` an environment variable, `--secret NAME` a secret one;
- `--reads/--writes/--updates ARTIFACT=WHERE`, WHERE being `--flag` (the flag's value),
  `--flag/file` (a file inside it), `env:VAR[/file]`, or a fixed path. A flag or variable not
  declared yet is declared with it (`file`, or `dir` when a file inside it is named);
- `--seed-arg FLAG` / `--seed-env VAR` declare the seed parameter;
- `--interface open|closed`; `--args-from-code` reads the node's argparse calls and declares the
  flags found there (types, defaults, `required`), as a starting point to review.

One element at a time:

```bash
rfpy node arg train epochs --type int --default 200
rfpy node arg train out-dir --type dir --required --writes model=model.npy
rfpy node var train OPENAI_API_KEY --secret
rfpy node file train assets/vocab.txt --reads vocab
rfpy node stream train stdin --none
rfpy node arg train lr --remove
```

`--input`, `--output` and `--option-env` are accepted as aliases of `--reads`, `--writes` and
`--var`.

## What the core does with it

The spec has an `interface` per node (mode, args, env, files, streams). From it the plugin derives
the fields artifact fingerprinting, replay, `--outputs-to`, state and container mounts use
(bindings, inputs, outputs, seed, options). On top:

- calls are checked before the run (`run`, `sail`, `serve`);
- every runlog records `invocation.parameters`, shown by `reproflow show`;
- `export parma` writes PARMA-light 2.1 node declarations from the interface
  ([reproflow and PARMA-light](overview.md#reproflow-and-parma-light)).

Not supported yet: positional arguments and subcommands (use `--interface open`), and data on
streams (stdin from a file, stdout written to a file and fingerprinted).

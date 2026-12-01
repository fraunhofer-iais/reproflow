<p align="center">
  <img src="assets/reproflow-logo.svg#only-light" alt="reproflow" width="460">
  <img src="assets/reproflow-logo-dark.svg#only-dark" alt="reproflow" width="460">
</p>

Reproducible runs for machine-learning projects. reproflow pins a project's whole environment
with Nix, records what every run used, and replays a run from its record, on the same machine, on
another one, or in a container. What still varies is measured, not guessed.

reproflow was built for **technical assessments of AI systems**, as part of the assessment tooling
developed at Fraunhofer IAIS in the project [ZERTIFIZIERTE KI](#acknowledgement): an assessment has
to show later exactly what ran, on which model and data, and that the result holds. It also packages
assessment steps as reproducible containers for
[PARMA-light](https://github.com/fraunhofer-iais/parma_light) workflows
([reproflow and PARMA-light](overview.md#reproflow-and-parma-light)).

```bash
rfpy init                                          # a plain Python project becomes a reproflow project
rfpy node add train --seed-arg seed --reads config=--config --writes model=--out-dir/model.npy
reproflow compile --commit                         # reproflow.spec.json + a Nix flake, locked
reproflow run .#train --seed 3 -- --config configs/train.json --out-dir out/t3
reproflow run "$(reproflow runs --node train --last)" --outputs-to out/replay   # model … identical
```

[Get started](getting-started.md){ .md-button .md-button--primary }
[How it works](overview.md){ .md-button }

## Use in AI assessments

| scenario | what reproflow contributes |
|---|---|
| **Third-party assessment**: a testing body assesses a model it didn't build | the customer's training or evaluation runs again under the recorded conditions; models and data are pinned by digest, so "the model we assessed" is unambiguous; runlogs document every test run |
| **Model selection**: candidates compared on the same data and metrics | one evaluation node with a pinned environment for every candidate; reprobench checks whether a ranking survives other seeds, thread counts or library versions |
| **Release gate**: every model version passes the same checks before it ships | the checks are nodes with fixed environments and declared interfaces; each gate run leaves a runlog that can be replayed and audited |
| **Compute-to-data**: the data may not leave its site | the step travels as a container with its complete, pinned environment, runs next to the data, and its runlog records what ran there |

Across all of them: profiles control what varies inside a run (seeds, threads, GPU kernels),
recorded API calls and service identities cover what can't be pinned (an LLM API, a served model),
and reprobench measures which interventions a result actually needs.

## Why

The same code gives different results for three kinds of reasons:

- **the environment**: other package versions, another CUDA, a variable left in the shell, a
  model downloaded today instead of last month;
- **the execution**: unseeded random generators, thread counts that split floating-point sums
  differently, GPU kernels with atomics;
- **the outside world**: an API that answers differently tomorrow, a served model someone
  redeployed.

reproflow pins what can be pinned (Nix closure, lock files, remote artifacts by digest), controls
what runs inside the process with **profiles** you choose per node, and **records** what can't be
pinned (API traffic, services, state), so every run can be replayed and compared.

## Where to go next

- [Getting started](getting-started.md): install reproflow and run a first node.
- [Overview](overview.md): the architecture, the features, the
  [supported range](overview.md#supported-tested-in-001), PARMA-light, and the
  [project's status](overview.md#status-and-maintenance).
- [A tour of reproflow](tour/index.md): every feature in eleven self-contained parts, with the
  example projects in [rf-py/examples](../rf-py/examples).
- [Reference](reference/cli-reproflow.md): the command-line tools, the plugin contract, rf-py
  and rf-py-sdk.

## Acknowledgement

reproflow was developed at [Fraunhofer IAIS](https://www.iais.fraunhofer.de).

This work was supported by the Ministry of Economic Affairs, Industry, Climate Action and Energy of
the State of North Rhine-Westphalia as part of the flagship project
[ZERTIFIZIERTE KI](https://www.zertifizierte-ki.de).

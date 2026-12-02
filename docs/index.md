<p align="center">
  <img src="assets/reproflow-logo.svg#only-light" alt="reproflow" width="460">
  <img src="assets/reproflow-logo-dark.svg#only-dark" alt="reproflow" width="460">
</p>

Reproducible runs for machine-learning projects. The same code gives different results for three
kinds of reasons: the **environment** (other package versions, another CUDA, a model downloaded
today instead of last month), the **execution** (unseeded random generators, thread counts, GPU
kernels with atomics) and the **outside world** (an API that answers differently tomorrow, a
redeployed model). reproflow pins what can be pinned with Nix, controls what varies inside the
process with profiles, and records what can't be pinned, so every run can be replayed and
compared, on the same machine, on another one, or in a container.

```bash
cp -r rf-py/examples/hello /tmp/hello && cd /tmp/hello      # a plain Python project
git init -q && git add -A && git commit -qm "plain python project"
rfpy init                                          # it becomes a reproflow project
rfpy node add hello --run hello.main:main --arg name=world --commit
reproflow compile --commit                         # reproflow.spec.json + a Nix flake, locked
reproflow run .#hello -- --name you                # built with Nix, run hermetically, recorded
reproflow run "$(reproflow runs --last)"           # replayed from its runlog
```

[Get started](getting-started.md){ .md-button .md-button--primary }
[How it works](overview.md){ .md-button }

## Use in AI assessments

reproflow was built for **technical assessments of AI systems**, alongside
[PARMA-light](https://github.com/fraunhofer-iais/parma_light), in the project
[ZERTIFIZIERTE KI](#acknowledgement). An assessment has to show later exactly what ran, on which
model and data, and that the result holds.

| scenario | what reproflow contributes |
|---|---|
| **Third-party assessment**: a testing body assesses a model it didn't build | the training or evaluation runs again under the recorded conditions; models and data are pinned by digest, so "the model we assessed" is unambiguous; runlogs document every test run |
| **Model selection**: candidates compared on the same data and metrics | one evaluation node with a pinned environment for every candidate; reprobench checks whether a ranking survives other seeds, thread counts or library versions |
| **Release gate**: every model version passes the same checks before it ships | the checks are nodes with fixed environments and declared interfaces; each gate run leaves a runlog that can be replayed and audited |
| **Compute-to-data**: the data may not leave its site | the step travels as a container with its pinned environment, runs next to the data, and its runlog records what ran there |
| **Assessment workflows**: steps composed in PARMA-light | `reproflow onboard && reproflow export parma` packages a step as a reproducible PARMA-light node ([details](overview.md#reproflow-and-parma-light)) |

## Where to go next

- [Getting started](getting-started.md): install reproflow and run a first node.
- [A tour of reproflow](tour/index.md): every feature in eleven self-contained parts.
- [Guide](node_interface.md): node interfaces, profiles, services, reprobench.
- [Reference](reference/cli-reproflow.md): the command-line tools, the plugin contract, rf-py and
  rf-py-sdk.

reproflow is a research prototype, maintained on a best-effort basis
([status](overview.md#status-and-maintenance)).

## Acknowledgement

reproflow was developed at [Fraunhofer IAIS](https://www.iais.fraunhofer.de).

This work was supported by the Ministry of Economic Affairs, Industry, Climate Action and Energy of
the State of North Rhine-Westphalia as part of the flagship project
[ZERTIFIZIERTE KI](https://www.zertifizierte-ki.de).

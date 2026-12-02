<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/reproflow-logo-dark.svg">
    <img src="docs/assets/reproflow-logo.svg" alt="reproflow" width="460">
  </picture>
</p>

Reproducible runs for machine-learning projects. reproflow pins a project's whole environment
with Nix, records what every run used, and replays a run from its record, on the same machine, on
another one, or in a container. What still varies is measured, not guessed.

reproflow was built for **technical assessments of AI systems** at Fraunhofer IAIS in the project
ZERTIFIZIERTE KI: an assessment has to show later exactly what ran, on which model and data, and
that the result holds. It also packages assessment steps as reproducible containers for
[PARMA-light](https://github.com/fraunhofer-iais/parma_light) workflows.

**Documentation: <https://fraunhofer-iais.github.io/reproflow/>**

## Install

reproflow is built from this repository with Nix: a multi-user installation (with its daemon, no
`sudo nix`) with `experimental-features = nix-command flakes` in `~/.config/nix/nix.conf`
([details](https://fraunhofer-iais.github.io/reproflow/getting-started/#nix)). rf-py-sdk (the
library node code imports) is served from a local package index until it is published on PyPI.

```bash
git clone https://github.com/fraunhofer-iais/reproflow && cd reproflow
nix build ./reproflow -o .tools/reproflow          # the core
nix build ./rf-py -o .tools/rfpy                    # the Python plugin
export PATH=$PWD/.tools/reproflow/bin:$PWD/.tools/rfpy/bin:$PATH
./dev.sh --update-local-pypi && (./dev.sh --start-local-pypi &)   # rf-py-sdk at http://127.0.0.1:8025/
```

Details: [getting started](docs/getting-started.md).

## Quickstart

```bash
cp -r rf-py/examples/hello /tmp/hello && cd /tmp/hello      # a plain Python project
git init -q && git add -A && git commit -qm "plain python project"
rfpy init                                          # it becomes a reproflow project
rfpy node add hello --run hello.main:main --arg name=world --commit
reproflow compile --commit                         # reproflow.spec.json + a Nix flake, locked
reproflow run .#hello -- --name you                # built with Nix, run hermetically, recorded
reproflow run "$(reproflow runs --last)"           # replayed from its runlog
```

Next: [a tour of reproflow](docs/tour/index.md) (every feature in eleven self-contained parts,
with the example projects in [rf-py/examples](rf-py/examples)) and the
[supported range](docs/overview.md#supported).

reproflow is a research prototype (version 0.0.1), maintained on a best-effort basis; see
[status and maintenance](docs/overview.md#status-and-maintenance).

## Acknowledgement

reproflow was developed at [Fraunhofer IAIS](https://www.iais.fraunhofer.de).

This work was supported by the Ministry of Economic Affairs, Industry, Climate Action and Energy of
the State of North Rhine-Westphalia as part of the flagship project
[ZERTIFIZIERTE KI](https://www.zertifizierte-ki.de).

## Contributing, license, citation

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md); security issues: [SECURITY.md](SECURITY.md).
reproflow is licensed under the [Apache License 2.0](LICENSE) (see [NOTICE](NOTICE)). If you use
it in research, please cite it ([CITATION.cff](CITATION.cff)).

# rf-py

reproflow's Python support: the authoring tool and language plugin `rfpy` (`src/rfpy/`, flake
templates in `templates/python/`), the SDK node code imports (`rf-py-sdk`, `import reproflow
as rf`, in [sdk/](sdk)), and the canonical example projects ([examples/](examples)).

## Build and test

```bash
nix build ./rf-py -o .tools/rfpy        # from the repository root: bin/rfpy, bin/reproflow-plugin-python
(cd rf-py && uv run --frozen --with pytest python -m pytest -q tests)   # unit tests
python3 rf-py/tests/examples/run_examples.py --rfpy .tools/rfpy/bin/rfpy   # examples vs. stored references
```

## Documentation

- [rf-py](https://fraunhofer-iais.github.io/reproflow/reference/rf-py/): usage, the plugin, the source layout;
  [rfpy CLI reference](https://fraunhofer-iais.github.io/reproflow/reference/cli-rfpy/).
- [rf-py-sdk](https://fraunhofer-iais.github.io/reproflow/reference/rf-py-sdk/): `apply_profile()` and the profile levels per framework.
- [A tour of reproflow](https://fraunhofer-iais.github.io/reproflow/tour/): every feature, part by part, with the examples;
  [node interface](https://fraunhofer-iais.github.io/reproflow/node_interface/), [services in rf-py](https://fraunhofer-iais.github.io/reproflow/guide/services/).

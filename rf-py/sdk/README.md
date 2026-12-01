# rf-py-sdk

What a reproflow node's own code calls (`import reproflow as rf`): `rf.apply_profile()` applies
the node's profile for every framework it uses and writes the runtime report; `@rf.node(...)`
declares nodes in code. No dependencies; frameworks are used if installed. The source is in
`src/reproflow/`.

## Build and test

```bash
./dev.sh --update-local-pypi                # from the repository root: build the wheel into the local index
./dev.sh --start-local-pypi &               # serve it at http://127.0.0.1:8025/
(cd rf-py && uv run --frozen --with pytest python -m pytest -q tests)   # rf-py's tests cover the SDK
```

## Documentation

- [rf-py-sdk](https://fraunhofer-iais.github.io/reproflow/reference/rf-py-sdk/): the profile levels and adapters per framework.
- [Getting started: the SDK index](https://fraunhofer-iais.github.io/reproflow/getting-started/#the-sdk-index),
  [contributing: the local package index](../../CONTRIBUTING.md#the-local-package-index-extending-rf-py-and-the-sdk).

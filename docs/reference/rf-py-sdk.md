# rf-py-sdk

What a reproflow node's own code calls (directory [rf-py/sdk/](../../rf-py/sdk)), as a normal
dependency (`rfpy addon add reproflow`; until rf-py-sdk is published on PyPI it is locked from the
repository's local package index, see [getting started](../getting-started.md#the-sdk-index)):

```python
import reproflow as rf

def main():
    args = parser.parse_args()
    rf.apply_profile()       # the node's profile, for every framework of the node; runtime report
    loader = DataLoader(dataset, **rf.dataloader_kwargs())
```

and node declarations in code (`@rf.node(...)` with `rf.arg`, `rf.env`, `rf.path`).
No dependencies; frameworks are used if installed.

## Profiles: `apply_profile()`

`apply_profile()` runs one adapter per framework the node declares
(`RF_RUNTIME_FRAMEWORKS`, baked by rf-py from the lock) at the node's level.

The levels, the thread setting and what each one sets per framework are on the
[profiles](../guide/profiles.md) page. Call `apply_profile()` first, before a framework runs its
first operation (TensorFlow's thread settings and JAX's CPU pinning only take effect then). Every
action is reported (applied, skipped with the reason, or failed) in the runtime report.

## A copy instead of a dependency

`rfpy addon add reproflow/runtime` (or `reproflow/decorators`) copies these
modules into a project instead, for projects that want the code in their own
source tree. rf-py (the `rfpy` command) is the authoring tool; node code never
imports it.

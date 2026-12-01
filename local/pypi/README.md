# Local package index

A PEP 503 "simple" index for `rf-py-sdk` (the library a node's code imports as
`import reproflow as rf`), served from this directory until the package is on PyPI, and for
testing changes to the SDK before a release.

```bash
./dev.sh --update-local-pypi     # build the SDK wheel from rf-py/sdk into local/pypi
./dev.sh --start-local-pypi      # serve it at http://127.0.0.1:8025/
```

`rfpy addon add reproflow` locks the SDK from this index by default; `RFPY_SDK_INDEX` points it
elsewhere (another port, a shared index, or later PyPI). The wheel is built with a fixed
`SOURCE_DATE_EPOCH`, so rebuilding the same code gives the same sha256 and existing `uv.lock`
files stay valid. Change the SDK's version when you change its code: a rebuilt wheel with the same
version but different content breaks the locks that pinned the old one.

The built files are not part of the repository (see `.gitignore`).

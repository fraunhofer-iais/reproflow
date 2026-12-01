"""Example tests: every rf-py example, set up as its README says, compiles to the stored reference.

    python3 tests/examples/run_examples.py [--rfpy CMD] [--update] [NAMES...]

For each examples/<name>/README.md, the bash block under "## Set up" (up to its
`git add` line) runs in a fresh git copy of the example, with `rfpy` being
CMD (default: $RFPY, else `rfpy`; it needs rf-py's packaged command,
which knows the templates and the renderer). Then `rfpy compile` writes
reproflow.spec.json and flake.nix, which must equal expected/<name>/. --update
writes them there instead. Examples that lock remote artifacts need the network;
examples that add rf-py-sdk lock it from the repository's local index (started
here if nothing serves http://127.0.0.1:8025/; build it with ./dev.sh --update-local-pypi).
"""
import argparse
import contextlib
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parents[1] / "examples"
OUTPUTS = ("reproflow.spec.json", "flake.nix")
LOCAL_INDEX = HERE.parents[2] / "local" / "pypi"
LOCAL_INDEX_PORT = 8025


@contextlib.contextmanager
def local_index():
    """The local rf-py-sdk index (what `rfpy addon add reproflow` locks against), for the duration of the tests."""
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", LOCAL_INDEX_PORT)) == 0:
            yield  # already served (./dev.sh --start-local-pypi)
            return
    if not (LOCAL_INDEX / "rf-py-sdk" / "index.html").exists():
        raise SystemExit(f"no rf-py-sdk in {LOCAL_INDEX}: run ./dev.sh --update-local-pypi in the repository first")
    server = subprocess.Popen([sys.executable, "-m", "http.server", str(LOCAL_INDEX_PORT), "--bind", "127.0.0.1"],
                              cwd=LOCAL_INDEX, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", LOCAL_INDEX_PORT)) == 0:
                    break
            subprocess.run(["sleep", "0.1"])
        yield
    finally:
        server.terminate()
        server.wait()


def setup_block(readme: Path) -> str:
    """The Set up block's commands, up to the git add that commits them."""
    m = re.search(r"^## Set up\n.*?^```bash\n(.*?)^```", readme.read_text(), re.M | re.S)
    if not m:
        raise SystemExit(f"{readme}: no bash block under '## Set up'")
    lines = []
    for line in m.group(1).splitlines():
        if line.startswith("git add"):
            break
        lines.append(line)
    return "\n".join(lines) + "\n"


def run(name: str, cmd: str, update: bool) -> bool:
    src = EXAMPLES / name
    with tempfile.TemporaryDirectory(prefix=f"rf-example-{name}-") as tmp:
        proj = Path(tmp) / name
        shutil.copytree(src, proj, ignore=shutil.ignore_patterns("__pycache__", "README.md", "out", "result"))
        git = lambda *a: subprocess.run(["git", *a], cwd=proj, check=True, capture_output=True)
        git("init", "-q"), git("add", "-A"), git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "plain")
        script = f'set -euo pipefail\nrfpy() {{ {cmd} "$@"; }}\n' + setup_block(src / "README.md") + f'{cmd} compile .\n'
        r = subprocess.run(["bash", "-c", script], cwd=proj, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"  {name}: FAILED\n{(r.stderr or r.stdout)[-1500:]}")
            return False
        expected = HERE / "expected" / name
        if update:
            expected.mkdir(parents=True, exist_ok=True)
            for f in OUTPUTS:
                shutil.copy(proj / f, expected / f)
            print(f"  {name}: reference written")
            return True
        bad = [f for f in OUTPUTS if not (expected / f).exists() or (expected / f).read_text() != (proj / f).read_text()]
        for f in bad:
            if (expected / f).exists():
                diff = subprocess.run(["diff", str(expected / f), str(proj / f)], capture_output=True, text=True).stdout
                print(f"  {name}: {f} differs from the reference:\n{diff[:3000]}")
            else:
                print(f"  {name}: no reference for {f} (run with --update)")
        if not bad:
            print(f"  {name}: ok")
        return not bad


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("names", nargs="*")
    p.add_argument("--rfpy", default=os.environ.get("RFPY", "rfpy"))
    p.add_argument("--update", action="store_true")
    a = p.parse_args()
    if os.sep in a.rfpy and not os.path.isabs(a.rfpy):
        a.rfpy = os.path.abspath(a.rfpy)  # each example runs in its own copy, not in the current directory
    names = a.names or sorted(d.name for d in EXAMPLES.iterdir() if (d / "README.md").exists() and "## Set up" in (d / "README.md").read_text())
    with local_index():
        results = [run(n, a.rfpy, a.update) for n in names]
    print(f"{sum(results)}/{len(results)} examples {'written' if a.update else 'match their reference'}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

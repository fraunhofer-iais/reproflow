"""Every example documents its setup in an executable README block and has a stored reference.

The slow part, setting each example up and compiling it, is tests/examples/run_examples.py
(it needs rf-py's packaged rfpy).
"""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("run_examples", HERE / "examples" / "run_examples.py")
run_examples = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_examples)


def test_examples_have_setup_blocks_and_references():
    examples = [d for d in run_examples.EXAMPLES.iterdir() if (d / "README.md").exists()
                and "## Set up" in (d / "README.md").read_text()]
    assert len(examples) >= 10
    for d in examples:
        block = run_examples.setup_block(d / "README.md")
        commands = [line for line in block.splitlines() if line and not line.startswith(" ")]
        assert commands and all(c.split()[0] in ("rfpy", "sed") for c in commands), (d.name, commands)
        for f in run_examples.OUTPUTS:
            assert (HERE / "examples" / "expected" / d.name / f).exists(), f"{d.name}: no reference {f}"

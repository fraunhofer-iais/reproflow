from __future__ import annotations

import unittest

from reprobench.spec import SpecError, expand_cases


def _spec(factors):
    return {
        "reference": {
            "subject": {"flake": "../subjects/demo", "app": "run_strong"},
            "invocation": {"args": ["--output-dir", "/tmp/out/{case_slug}"], "env": {}},
        },
        "factors": factors,
    }


class StackFactorTests(unittest.TestCase):
    def test_stack_sets_its_parts_together(self) -> None:
        stack = {
            "name": "stack",
            "kind": "stack",
            "values": [
                {"label": "torch-2.4-py3.10", "dependencies": {"torch": "2.4.1", "numpy": "<2"},
                 "workspace": {"requires_python": ">=3.10,<3.11", "reproflow_python": "python310"}},
                {"label": "torch-2.9-py3.12", "dependencies": {"torch": "2.9.1"},
                 "workspace": {"requires_python": ">=3.12,<3.13", "reproflow_python": "python312"},
                 "env": {"PROBE_NOTE": 1}},
            ],
        }
        level = {"name": "level", "kind": "subject", "target": "app", "values": ["run_exact", "run_strong"]}
        cases = expand_cases(_spec([stack, level]))
        self.assertEqual(len(cases), 4)
        first = cases[0]
        self.assertEqual(first["name"], "stack=torch-2.4-py3.10,level=run_exact")
        self.assertEqual(first["factors"], {"stack": "torch-2.4-py3.10", "level": "run_exact"})
        self.assertEqual(first["invocation"]["dependencies"], {"torch": "2.4.1", "numpy": "<2"})
        self.assertEqual(first["invocation"]["workspace"]["reproflow_python"], "python310")
        self.assertEqual(cases[2]["invocation"]["env"]["PROBE_NOTE"], "1")
        self.assertIn("stack-torch-2.9-py3.12", cases[3]["invocation"]["args"][1])

    def test_stack_values_need_labels_and_known_parts(self) -> None:
        with self.assertRaises(SpecError):
            expand_cases(_spec([{"name": "s", "kind": "stack", "values": [{"dependencies": {}}]}]))
        with self.assertRaises(SpecError):
            expand_cases(_spec([{"name": "s", "kind": "stack", "values": [{"label": "x", "args": []}]}]))


if __name__ == "__main__":
    unittest.main()

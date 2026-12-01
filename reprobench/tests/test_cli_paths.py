from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reprobench.backends import (
    BackendError,
    detect_backend,
    resolve_subject_flake,
    variant_pre_commands,
)
from reprobench.main import build_case_command, build_run_manifest, compare_run_report
from reprobench.spec import expand_cases


class ReprobenchPathResolutionTests(unittest.TestCase):
    def test_resolve_subject_flake_uses_spec_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            spec_path = root / "specs" / "demo.json"
            spec_path.parent.mkdir(parents=True)
            target = (root / "bench" / "demo").resolve()
            target.mkdir(parents=True)

            resolved = resolve_subject_flake("../bench/demo", spec_path)
            self.assertEqual(resolved, target)

    def test_build_case_command_resolves_relative_executor_and_subject_flakes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            spec_path = root / "specs" / "demo.json"
            spec_path.parent.mkdir(parents=True)

            case = {
                "subject": {"flake": "../bench/demo", "app": "train"},
                "executor": {
                    "kind": "reproflow",
                    "subject": {"flake": "../reproflow", "app": "reproflow"},
                },
                "invocation": {
                    "args": ["--epochs", "1"],
                    "env": {"RF_ENV_MODE": "repro"},
                },
            }

            command = build_case_command(case, spec_path=spec_path)
            self.assertEqual(command[0:3], ["nix", "run", f"{(root / 'reproflow').resolve()}#reproflow"])
            self.assertIn(f"{(root / 'bench' / 'demo').resolve()}#train", command)

    def test_expand_cases_interpolates_factor_values_into_args_and_env(self) -> None:
        spec = {
            "kind": "reprobench_spec",
            "reference": {
                "subject": {"flake": "../bench/demo", "app": "train"},
                "invocation": {
                    "args": ["--output-dir", "/tmp/run-{seed}-{case_slug}"],
                    "env": {"RUN_LABEL": "{case_name}"},
                },
            },
            "factors": [
                {
                    "name": "seed",
                    "kind": "arg",
                    "target": "--seed",
                    "values": [1337],
                }
            ],
        }

        cases = expand_cases(spec)
        self.assertEqual(len(cases), 1)
        case = cases[0]
        self.assertEqual(case["name"], "seed=1337")
        self.assertEqual(
            case["invocation"]["args"],
            ["--output-dir", "/tmp/run-1337-seed-1337", "--seed", "1337"],
        )
        self.assertEqual(case["invocation"]["env"]["RUN_LABEL"], "seed=1337")

    def test_build_run_manifest_records_spec_and_executor_identity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            spec_path = root / "demo.json"
            spec_path.write_text(
                '{"kind":"reprobench_spec","name":"demo","reference":{"subject":{"flake":"../bench/demo","app":"train"}}}',
                encoding="utf-8",
            )
            spec = {
                "kind": "reprobench_spec",
                "name": "demo",
                "reference": {"subject": {"flake": "../bench/demo", "app": "train"}},
            }
            cases = [{"name": "reference"}]
            reports = [{"name": "reference", "status": "dry-run"}]

            manifest = build_run_manifest(
                spec=spec,
                spec_path=spec_path,
                cases=cases,
                reports=reports,
                dry_run=True,
                case_timeout_s=None,
            )

            self.assertEqual(manifest["kind"], "reprobench_run_report")
            self.assertEqual(manifest["spec"]["path"], str(spec_path))
            self.assertEqual(manifest["spec"]["name"], "demo")
            self.assertEqual(manifest["case_manifest"]["case_count"], 1)
            self.assertEqual(manifest["reports"], reports)
            self.assertEqual(manifest["executor"]["name"], "reprobench")
            self.assertIn("entrypoint_hash", manifest["executor"])
            self.assertEqual(manifest["executor"]["entrypoint_fingerprint"]["strategy"], "file_bytes")
            self.assertIn("expanded_cases_hash", manifest["case_manifest"])
            self.assertEqual(manifest["case_manifest"]["expanded_cases_fingerprint"]["strategy"], "canonical_json")
            self.assertFalse(manifest["executor"]["flake_packaged"])

    def test_compare_run_report_computes_metric_and_provenance_deltas(self) -> None:
        run_report = {
            "reports": [
                {
                    "name": "reference",
                    "status": "ok",
                    "backend": "direct",
                    "materialized_flake": "/tmp/reference",
                    "env": {"CUDA_VISIBLE_DEVICES": "0"},
                    "dependencies": {"torch": "2.3.1"},
                    "wallclock_s": 10.0,
                    "peak_rss_mb": 100.0,
                    "outputs": {
                        "metrics": {"summary.train.best_map": 0.2},
                        "identities": {
                            "evaluator_identity": {"sha256": "eval-a"},
                            "checkpoint_selection_rule": {"kind": "max_validation_map"},
                            "config_identity": {
                                "sha256": "cfg-a",
                                "fingerprint": {"strategy": "canonical_json", "algorithm": "sha256", "required": True, "value": "cfg-a"},
                            },
                        },
                    },
                    "reproflow_runlog": {
                        "runtime_profile": {"name": "reproflow/torch_strong"},
                        "runtime_adapters": [],
                        "target": {"kind": "flake"},
                        "profiling": {"output_dir": {"bytes": 1000}},
                        "executor": {"hash": "abc"},
                    },
                },
                {
                    "name": "candidate",
                    "status": "ok",
                    "backend": "direct",
                    "materialized_flake": "/tmp/candidate",
                    "env": {"CUDA_VISIBLE_DEVICES": "1"},
                    "dependencies": {"torch": "2.4.0"},
                    "wallclock_s": 12.0,
                    "peak_rss_mb": 125.0,
                    "outputs": {
                        "metrics": {"summary.train.best_map": 0.25},
                        "identities": {
                            "evaluator_identity": {"sha256": "eval-b"},
                            "checkpoint_selection_rule": {"kind": "max_validation_map"},
                            "config_identity": {
                                "sha256": "cfg-b",
                                "fingerprint": {"strategy": "canonical_json", "algorithm": "sha256", "required": True, "value": "cfg-b"},
                            },
                        },
                    },
                    "reproflow_runlog": {
                        "runtime_profile": {"name": "reproflow/torch_strong"},
                        "runtime_adapters": [],
                        "target": {"kind": "flake"},
                        "profiling": {"output_dir": {"bytes": 1300}},
                        "executor": {"hash": "def"},
                    },
                },
            ]
        }

        comparison = compare_run_report(run_report, baseline_name="reference")
        self.assertEqual(comparison["baseline_case"], "reference")
        self.assertIn("profiling_summary", comparison)
        self.assertAlmostEqual(comparison["profiling_summary"]["wallclock_s"]["mean"], 11.0)
        self.assertAlmostEqual(
            comparison["profiling_summary"]["reproflow.output_dir.bytes"]["max"], 1300.0
        )
        candidate = comparison["comparisons"][1]
        self.assertEqual(candidate["name"], "candidate")
        self.assertAlmostEqual(
            candidate["metric_deltas"]["summary.train.best_map"]["delta"],
            0.05,
        )
        self.assertAlmostEqual(candidate["profiling_deltas"]["wallclock_s"]["delta"], 2.0)
        self.assertAlmostEqual(candidate["profiling_deltas"]["reproflow.output_dir.bytes"]["delta"], 300.0)
        self.assertIn("evaluator_identity", candidate["identity_diff"])
        self.assertIn("config_identity", candidate["identity_diff"])
        self.assertIn("dependencies", candidate["provenance_diff"])
        self.assertIn("env", candidate["provenance_diff"])

    def test_identities_follow_a_naming_convention(self) -> None:
        from reprobench.main import collect_identities
        summary = {"config_identity": {"sha256": "c"}, "train": {"dataloader_randomness": {"seed": 1}, "loss": 0.3},
                   "prepared_dataset": {"split_identity": "s", "rows": 10}, "accuracy": 0.9}
        self.assertEqual(collect_identities(summary), {"config_identity": {"sha256": "c"},
                                                       "train.dataloader_randomness": {"seed": 1},
                                                       "prepared_dataset.split_identity": "s"})

    def test_backend_is_language_agnostic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            compiled, plain = Path(td) / "compiled", Path(td) / "plain"
            compiled.mkdir()
            plain.mkdir()
            (compiled / "reproflow.spec.json").write_text("{}")
            (plain / "pyproject.toml").write_text("[project]\n")  # a pyproject alone means nothing to reprobench
            self.assertEqual(detect_backend(str(compiled), Path(td) / "s.json"), "compiled_project")
            self.assertEqual(detect_backend(str(plain), Path(td) / "s.json"), "direct")

    def test_variant_is_relocked_and_recompiled_with_the_executor(self) -> None:
        spec_path = Path("/bench/specs/demo.json")
        case = {"executor": {"kind": "reproflow", "subject": {"flake": "../../reproflow", "app": "reproflow"},
                             "plugins": [{"flake": "../../rf-py", "app": "rfpy"}]}}
        pre = variant_pre_commands(case, spec_path=spec_path, source_dir=Path("/s"), variant_dir=Path("/v"),
                                   change={"dependencies": {"torch": "2.4.1"}})
        self.assertEqual(len(pre), 1)  # reprobench neither edits nor relocks the subject itself
        self.assertEqual(pre[0]["command"], ["nix", "run", "/reproflow#reproflow", "--", "variant", "/s", "--out", "/v",
                                             "--set", '{"dependencies": {"torch": "2.4.1"}}', "--force"])
        self.assertEqual(pre[0]["env"], {"RF_PLUGINS": "nix run /rf-py#rfpy --"})

    def test_expanded_cases_keep_the_executor_plugins(self) -> None:
        spec = {
            "kind": "reprobench_spec",
            "name": "demo",
            "reference": {
                "subject": {"flake": "../subject", "app": "train"},
                "executor": {"kind": "reproflow", "subject": {"flake": "../reproflow", "app": "reproflow"},
                             "plugins": [{"flake": "../rf-py", "app": "rfpy"}]},
                "invocation": {"args": []},
            },
            "factors": [{"name": "seed", "kind": "arg", "target": "--seed", "values": [0]}],
        }
        case = expand_cases(spec)[0]
        self.assertEqual(case["executor"]["plugins"], [{"flake": "../rf-py", "app": "rfpy"}])

    def test_variant_needs_a_declared_plugin(self) -> None:
        case = {"name": "c", "executor": {"kind": "reproflow", "subject": {"flake": "/r", "app": "reproflow"}}}
        with self.assertRaises(BackendError):
            variant_pre_commands(case, spec_path=Path("/s.json"), source_dir=Path("/s"), variant_dir=Path("/v"), change={})

if __name__ == "__main__":
    unittest.main()

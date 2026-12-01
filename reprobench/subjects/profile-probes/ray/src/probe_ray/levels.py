"""The same Ray probe under each level (--device cpu|cuda): run_none, run_seeded, run_pinned, run_deterministic, run_serial."""
import reproflow as rf

from .common import main


@rf.node(summary="probe at level none", profile="none", seed=rf.arg("--seed", default=0), options={"env": ["CUDA_VISIBLE_DEVICES"]},
         outputs={"summary": rf.arg("--output-dir", file="summary.json", format="json"),
                  "mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")})
def run_none() -> None:
    main()


@rf.node(summary="probe at level seeded", profile="seeded", seed=rf.arg("--seed", default=0), options={"env": ["CUDA_VISIBLE_DEVICES"]},
         outputs={"summary": rf.arg("--output-dir", file="summary.json", format="json"),
                  "mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")})
def run_seeded() -> None:
    main()


@rf.node(summary="probe at level seeded with 8 fixed threads", profile="seeded", threads=8, seed=rf.arg("--seed", default=0), options={"env": ["CUDA_VISIBLE_DEVICES"]},
         outputs={"summary": rf.arg("--output-dir", file="summary.json", format="json"),
                  "mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")})
def run_pinned() -> None:
    main()


@rf.node(summary="probe at level deterministic", profile="deterministic", seed=rf.arg("--seed", default=0), options={"env": ["CUDA_VISIBLE_DEVICES"]},
         outputs={"summary": rf.arg("--output-dir", file="summary.json", format="json"),
                  "mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")})
def run_deterministic() -> None:
    main()


@rf.node(summary="probe at level serial", profile="serial", seed=rf.arg("--seed", default=0), options={"env": ["CUDA_VISIBLE_DEVICES"]},
         outputs={"summary": rf.arg("--output-dir", file="summary.json", format="json"),
                  "mlflow": rf.env("RF_MLFLOW_DIR", kind="directory")})
def run_serial() -> None:
    main()

"""Ray probe: one component per way Ray makes a run differ, each with the level expected to fix it.

  data_unique        Ray Data unique() (hash order in Ray 2.7, as Made-With-ML uses it; sorted in 2.60)
  worker_set_order   iteration order of a set of strings inside a Ray task          -> strong (PYTHONHASHSEED)
  data_order         map_batches results in completion order (random task times) -> solid (preserve_order)
  actor_random       unseeded numpy/torch randomness inside actors (workers)      -> exact (worker setup hook)
  train_weights      Ray Train TorchTrainer, 2 CPU workers (gloo) or 1 GPU worker -> exact (CPU), solid/strong (cuDNN)
  tune_configs       Ray Tune random search: sampled configs                      -> exact (driver numpy seed)
  mlflow_metrics     metrics logged to MLflow by the trials; tags from rf-py-sdk  -> as train/tune
"""
from __future__ import annotations

import json
import os
import tempfile
import time

import numpy as np

WORDS = [f"tag-{i:03d}-{w}" for i, w in enumerate("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu".split() * 4)]


def _jitter() -> None:
    # task duration from the OS RNG (never seeded): completion order varies run to run
    time.sleep(int.from_bytes(os.urandom(1), "little") / 2000)


def _shift(batch):
    _jitter()
    batch["id"] = batch["id"] * 3 + 1
    return batch


def run(args):
    import ray
    import ray.data
    import torch
    from ray import train, tune
    from ray.train import ScalingConfig
    from ray.train.torch import TorchTrainer

    gpu = args.device == "cuda"
    ray.init(num_cpus=4, num_gpus=1 if gpu else 0, include_dashboard=False, log_to_driver=False)
    store = tempfile.mkdtemp(prefix="ray-probe-")
    components: dict[str, bytes] = {}
    metrics: dict[str, float] = {}

    # 1. unique(): Made-With-ML builds its class index from this
    ds = ray.data.from_items([{"tag": w} for w in WORDS], override_num_blocks=4)
    components["data_unique"] = json.dumps(ds.unique("tag")).encode()

    @ray.remote
    def set_order(words):
        return list(set(words))
    components["worker_set_order"] = json.dumps(ray.get(set_order.remote(WORDS))).encode()

    # 2. completion order of parallel map_batches
    order = ray.data.range(64, override_num_blocks=16).map_batches(_shift, batch_size=4).take_all()
    components["data_order"] = json.dumps([r["id"] for r in order]).encode()

    # 3. randomness inside workers, nobody seeds it in the code
    @ray.remote
    class Sampler:
        def draw(self):
            return [float(np.random.rand()), float(torch.rand(1).item())]
    actors = [Sampler.remote() for _ in range(2)]
    components["actor_random"] = json.dumps(ray.get([a.draw.remote() for a in actors])).encode()

    # 4. distributed training: model init and data order inside the workers
    def train_loop(config):
        import torch.nn as nn
        dev = train.torch.get_device()
        model = nn.Sequential(nn.Conv2d(3, 16, 3), nn.ReLU(), nn.Conv2d(16, 16, 3), nn.ReLU(),
                              nn.AvgPool2d(4), nn.Flatten(), nn.LazyLinear(4))
        model(torch.zeros(1, 3, 12, 12))
        model = train.torch.prepare_model(model)
        opt = torch.optim.SGD(model.parameters(), lr=config["lr"])
        g = torch.Generator().manual_seed(1234)
        x, y = torch.randn(256, 3, 12, 12, generator=g), torch.randint(0, 4, (256,), generator=g)
        for step in range(config["steps"]):
            idx = torch.randint(0, 256, (32,))  # global torch RNG of the worker
            loss = nn.functional.cross_entropy(model(x[idx].to(dev)), y[idx].to(dev))
            opt.zero_grad()
            loss.backward()
            opt.step()
        state = {k: v.detach().cpu() for k, v in model.state_dict().items()}
        blob = b"".join(state[k].numpy().tobytes() for k in sorted(state))
        if train.get_context().get_world_rank() == 0:  # same host: a file is the simplest channel back
            with open(config["out"], "w") as fh:
                json.dump({"loss": float(loss), "weights": blob.hex()}, fh)
        train.report({"loss": float(loss)})

    trainer = TorchTrainer(train_loop, train_loop_config={"lr": 0.05, "steps": 20, "out": os.path.join(store, "weights.json")},
                           scaling_config=ScalingConfig(num_workers=1 if gpu else 2, use_gpu=gpu),
                           run_config=train.RunConfig(storage_path=store, name="train"))
    trainer.fit()
    with open(os.path.join(store, "weights.json")) as fh:
        trained = json.load(fh)
    components["train_weights"] = bytes.fromhex(trained["weights"])
    metrics["train_loss"] = trained["loss"]

    # 5. + 6. hyperparameter search, trials log to MLflow
    import mlflow

    def trial(config):
        with mlflow.start_run(run_name=f"lr={config['lr']:.6f}") as run:
            g = np.random.default_rng(7)
            w = g.normal(size=8)
            noise = np.random.normal(size=8)  # worker numpy RNG
            score = float(((w - config["lr"] * 10) ** 2).sum() + (noise ** 2).sum())
            mlflow.log_params(config)
            mlflow.log_metric("score", score)
            tags = mlflow.get_run(run.info.run_id).data.tags
        tune.report({"score": score, "rf_tags": sorted(t for t in tags if t.startswith("reproflow."))})

    tuner = tune.Tuner(trial, param_space={"lr": tune.uniform(1e-4, 1e-1)},
                       tune_config=tune.TuneConfig(num_samples=4, max_concurrent_trials=2),
                       run_config=tune.RunConfig(storage_path=store, name="tune"))
    grid = tuner.fit()
    rows = sorted((r.config["lr"], r.metrics["score"]) for r in grid)
    components["tune_configs"] = json.dumps([lr for lr, _ in rows]).encode()
    components["mlflow_metrics"] = json.dumps([s for _, s in rows]).encode()
    tags = grid[0].metrics["rf_tags"]
    metrics["mlflow_rf_tags"] = float(len(tags))
    print("mlflow tags from rf-py-sdk:", tags)
    ray.shutdown()
    return components, metrics

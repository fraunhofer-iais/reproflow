"""Services for benchmark cases (reference.invocation.services, see docs/guide/services.md).

reprobench is the experiment orchestrator: it starts the services a case needs with
`reproflow serve FLAKE#APP`, waits until the gateway reports them ready, passes each case
`--service NAME=URL` and stops them (SIGINT, so their runlogs are written) when the run ends.
Cases that need the same service (flake, app, args, env) share one instance. A service given
by url is an endpoint someone else runs: nothing is started. reprobench knows no protocol or
engine: a service is a node that listens and gets ready.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from typing import Any, Callable

READY = re.compile(r"Service ready after [0-9.]+s: (http://\S+)")
STOPPED = re.compile(r"Service: stopping \(([^)]*\)?)\)")
RUNLOG = re.compile(r"Run log written to (\S+)")


class ServiceError(RuntimeError):
    pass


class ServicePool:
    def __init__(self, resolve_flake: Callable[[str], str], start_timeout_s: int = 3600):
        self.resolve_flake = resolve_flake
        self.start_timeout_s = start_timeout_s
        self.running: dict[str, dict[str, Any]] = {}

    @staticmethod
    def key(flake: str, svc: dict[str, Any]) -> str:
        return json.dumps({"flake": flake, "app": svc.get("app"), "args": svc.get("args") or [],
                           "env": svc.get("env") or {}}, sort_keys=True)

    def command(self, executor: dict[str, Any] | None, flake: str, svc: dict[str, Any]) -> list[str]:
        if not executor or executor.get("kind") != "reproflow":
            raise ServiceError("services need a reproflow executor (reference.executor)")
        reproflow = f"{self.resolve_flake(executor['subject']['flake'])}#{executor['subject']['app']}"
        cmd = ["nix", "run", reproflow, "--", "serve", f"{flake}#{svc['app']}"]
        if svc.get("env"):
            cmd += ["--env_mode", "repro", "--env", *[f"{k}={v}" for k, v in svc["env"].items()]]
        if svc.get("args"):
            cmd += ["--", *[str(a) for a in svc["args"]]]
        return cmd

    def endpoints(self, services: dict[str, Any], *, subject_flake: str, executor: dict[str, Any] | None,
                  dry_run: bool = False, log: Callable[[str], None] = print) -> dict[str, dict[str, Any]]:
        """NAME -> {url, app, flake, external, run}: started (or reused) for one case."""
        out = {}
        for name, svc in sorted(services.items()):
            if svc.get("url"):
                out[name] = {"url": svc["url"], "external": True}
                continue
            flake = self.resolve_flake(svc.get("flake") or subject_flake)
            key = self.key(flake, svc)
            if dry_run:
                out[name] = {"url": "http://(started-by-reprobench)", "app": svc["app"], "flake": flake,
                             "command": self.command(executor, flake, svc), "external": False}
                continue
            if key not in self.running:
                self.running[key] = self.start(name, executor, flake, svc, log)
            run = self.running[key]
            out[name] = {"url": run["url"], "app": svc["app"], "flake": flake, "external": False,
                         "command": run["command"]}
        return out

    def start(self, name: str, executor, flake: str, svc: dict[str, Any], log) -> dict[str, Any]:
        cmd = self.command(executor, flake, svc)
        log(f"[reprobench] starting service {name}: {' '.join(cmd)}")
        env = {**os.environ, **{str(k): str(v) for k, v in (svc.get("env") or {}).items()}}
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env,
                                start_new_session=True)  # its own group: a stop reaches the whole service
        run: dict[str, Any] = {"proc": proc, "command": cmd, "url": None, "stderr": [], "name": name}
        ready = threading.Event()

        def read():
            for line in proc.stderr:
                run["stderr"].append(line)
                if m := READY.search(line):
                    run["url"] = m.group(1)
                    ready.set()
                if m := RUNLOG.search(line):
                    run["runlog"] = m.group(1)
            ready.set()  # ended

        threading.Thread(target=read, daemon=True).start()
        if not ready.wait(self.start_timeout_s) or not run["url"]:
            self.stop_one(run)
            tail = "".join(run["stderr"][-20:])
            raise ServiceError(f"service {name} did not become ready:\n{tail}")
        log(f"[reprobench] service {name} ready at {run['url']}")
        return run

    def stop_one(self, run: dict[str, Any], grace_s: int = 60) -> None:
        proc = run["proc"]
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(grace_s)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        time.sleep(0.5)  # let the reader see the last lines (runlog path)

    def stop_all(self) -> list[dict[str, Any]]:
        stopped = []
        for run in self.running.values():
            self.stop_one(run)
            stopped.append({"name": run["name"], "url": run["url"], "runlog": run.get("runlog"),
                            "command": run["command"]})
        self.running.clear()
        return stopped


def service_flags(endpoints: dict[str, dict[str, Any]]) -> list[str]:
    """`reproflow run` options that connect a case to its services."""
    flags = []
    for name, ep in sorted(endpoints.items()):
        flags += ["--service", f"{name}={ep['url']}"]
    return flags


def summarize_services(runlog: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a case's runlog says about the services it used (identity, recording)."""
    services = (runlog or {}).get("services")
    if not services:
        return None
    out = {}
    for name, s in services.items():
        traffic = s.get("traffic") or {}
        out[name] = {k: v for k, v in {
            "endpoint_source": s.get("endpoint_source"), "identity": s.get("identity"),
            "identity_check": s.get("identity_check"), "pin_status": s.get("pin_status"),
            "identities_seen": s.get("identities_seen"), "recording": traffic.get("recording"),
            "traffic_fingerprint": traffic.get("fingerprint"), "requests": traffic.get("requests"),
            "recording_off": s.get("recording_off")}.items() if v not in (None, [], "")}
    return out

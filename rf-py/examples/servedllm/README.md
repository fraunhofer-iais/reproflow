# servedllm

A local LLM as a service node (llama.cpp's OpenAI-compatible server on a pinned GGUF model) and a client node that asks it questions. The client's runs record which service answered and all traffic, so they replay without the service.

Tour: [part 9](../../../docs/tour/served-model.md) and the guide [services](../../../docs/guide/services.md), which explain every step, the identity document and the opt-outs.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init
sed -i 's/^nixpkgs = .*/nixpkgs = "nixos-unstable"    # llama.cpp with a server-side prompt-cache switch/' pyproject.toml
sed -i 's/^\[tool.reproflow\]$/[tool.reproflow.tools]\npackages = ["llama-cpp"]\n\n[tool.reproflow]/' pyproject.toml
rfpy artifact add model --hf Qwen/Qwen2.5-0.5B-Instruct-GGUF --include qwen2.5-0.5b-instruct-q4_k_m.gguf --no-store
rfpy node add llm --run servedllm.llm:serve --profile serial --input model --service --ready-http /health --start-timeout 600 --protocol openai-chat
rfpy node add answer --run servedllm.answer:main --outputs answers=--out --uses llm env=LLM_BASE_URL node=llm path=/v1
rfpy artifact add answers --format json
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
reproflow serve .#llm                       # terminal 1: the service behind its gateway; Ctrl-C stops it
reproflow run .#answer -- --out out/a.json  # terminal 2: finds the running service, records the traffic
reproflow resend RUNLOG                     # the recorded requests again: same answers?
reproflow run RUNLOG --outputs-to out/replay  # after Ctrl-C: replays the client without the service
```

On a GPU: add `cuda = true` to `[tool.reproflow.tools]` and `cuda_archs = "7.0"` (your GPUs) to
`[tool.reproflow]`; llama.cpp is then built with CUDA (from source: nixpkgs' cache has other
architectures), and `reproflow serve .#llm --env CUDA_VISIBLE_DEVICES=1` picks the GPU.

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.

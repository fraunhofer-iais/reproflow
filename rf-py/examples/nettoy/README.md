# nettoy

A node that asks a chat API (official openai SDK) and fetches over HTTPS: the network recorder, replay without the API.

Tour: [part 8](../../../docs/tour/llm-api.md), which explains every step and its output.

## Set up

In a copy of this directory, as a git repository (`git init -q && git add -A && git commit -qm plain`):

```bash
rfpy init --with-scripts
rfpy artifact add answers --format json
rfpy node update ask --network record --option-env OPENAI_API_KEY --option-env OPENAI_BASE_URL \
    --output answers=--out-dir/answers.json
git add -A && git commit -qm reproflow
reproflow check && reproflow compile --commit
```

## Run

```bash
python3 fake_openai.py 18471 &    # a stand-in API for trying it out (random answers, no key)
reproflow run .#ask --env OPENAI_API_KEY=sk-dummy OPENAI_BASE_URL=http://127.0.0.1:18471/v1 -- --out-dir out/rec
```

rf-py's example tests run the Set up block (the commands before `git add`) and
compare the resulting reproflow.spec.json and flake.nix with a stored reference.

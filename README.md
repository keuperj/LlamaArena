# LlamaArena

A Linux-hosted blind comparison for a fixed roster of **2–5 OpenAI-compatible chat models**. Humans and agents submit their own prompts, compare every model in randomized order, and pick one winner. The public leaderboard changes only when the administrator publishes a snapshot.

## Start locally

Use Python 3.11+ on Linux with PAM and a working `login` PAM service. Run as your **ordinary user**, not root or sudo. From the repository:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python arena.py
```

Visit `http://127.0.0.1:8000/admin`. Enter the Linux password of the account running the process. The server derives the username from its real UID; no separate arena admin account is needed. Passwordless, MFA or interactive PAM stacks may require a different deployment; there is no fallback password. Sessions expire after one hour or a restart.

1. Add each model’s display name, provider model ID, endpoint (base URL such as `http://localhost:11434/v1`, or the complete `/chat/completions` URL), and optional bearer key. Use HTTPS for non-local providers.
2. Finalize your roster **before inviting voters**. The first successful round locks it permanently for this database. A failed or partial comparison cannot be voted on.
3. Open `/` to compare answers. The winner and identities are revealed after voting. `/results` shows the last admin-published cumulative vote counts, not live totals.

## Agent REST API

Interactive schema: `/docs`; machine-readable schema: `/openapi.json`. No credentials needed to create a round. Each returned token authorizes exactly one ballot for that round. Keep it private.

```python
import httpx

with httpx.Client(base_url='http://127.0.0.1:8000', timeout=90) as client:
    response = client.post('/api/rounds', json={'prompt': 'Explain why the sky is blue.'})
    response.raise_for_status()
    round_ = response.json()
    for answer in round_['answers']:
        print(answer['choice'], answer['text'])
    best = input('Best choice: ').strip().upper()  # an agent supplies its own choice here
    vote = client.post(f"/api/rounds/{round_['id']}/vote", json={
        'choice': best, 'vote_token': round_['vote_token']})
    vote.raise_for_status()
    print(vote.json())
```

`GET /api/status` reports roster size; `GET /api/results` returns publication number, UTC timestamp and scores. Duplicate votes return 409, invalid tokens 403, unavailable models 502/504, and concurrency limits 429. The server assigns `agent` to API ballots and `human` to browser-flow ballots. This records **submission channel**, not proof of personhood. An automated browser can still use the human flow; one ballot per round does not mean one ballot per person.

## Storage and deployment

SQLite defaults to `~/.local/share/llamaarena/arena.sqlite3`. Set `LLAMAARENA_DATA` to a dedicated owner-only directory (0700) to run a separate competition. Back up this directory securely: model keys are stored in plaintext inside the protected database. Prompts and answers are forwarded to model providers, not stored by the arena. Round mappings, token hashes, votes, timestamps, and published scores persist across restarts.

Run **one process / one worker** per database. For remote access, terminate HTTPS at a trusted reverse proxy, bind Uvicorn to loopback, and trust forwarded headers only from that proxy. Set request size, participant access, rate limits and provider spending quotas before exposing inference publicly. The built-in four-round concurrency cap is not a per-user quota. Do not proxy or log Linux passwords, tokens or provider credentials in plaintext across untrusted networks.

## Tests and attribution

Run `.venv/bin/python -m unittest -v`. Integration tests use a local mock provider and mock PAM, so no Linux password or paid model key is needed. Confirm actual PAM login on the deployment host.

The logo and base theme in `static/` come from `keuperj/Llameros`, revision `38c4b4d18d60218ea76771be04fd4dc37930f87e`. Their MIT license is included in `static/LLAMEROS-LICENSE.txt`.

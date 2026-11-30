# LlamaArena

## About the project

LlamaArena is a self-hosted Python web app for comparing a fixed roster of **2–5 OpenAI-compatible chat models**. Start with one of five editable example prompts or write your own. Each model answers the same question, and voters choose a response before seeing who wrote it. External agents can run the same comparison through the REST API.

The public leaderboard shows the latest admin-published snapshot. Switch between **All votes**, **Humans only**, and **Agents only** to see whether browser and API voters prefer different models. Switching views re-ranks the same snapshot; it does not include unpublished votes.

## Screenshots

**User screen.** Write a prompt, choose an example, or replay a shared comparison.

![Arena page with example prompts, a populated prompt box, the replay-sharing checkbox, and the Compare answers button](docs/screenshots/arena.png)

**Results screen.** The published leaderboard separates human and agent votes. The counts below are illustrative demo data.

![Results page with three models ranked by stacked human and agent vote bars and filters for each voting channel](docs/screenshots/results.png)

## Start locally

Browser answers display Markdown headings, lists, tables, code, and inline or display LaTeX (`$…$`, `$$…$$`, `\(…\)`, `\[…\]`). Install **Pandoc** on the arena host and make sure `pandoc` is on the server process’s `PATH` to enable formatting. Math is rendered locally as native MathML; code examples stay literal. Raw HTML and embedded remote images are not enabled. If Pandoc is unavailable, conversion fails, or a reply exceeds the formatting limit (64 KiB input), the answer remains readable as plain text. The REST API still returns original text.

Use Python 3.11+ on Linux with PAM and a working `login` PAM service. Run as your **ordinary user**, not root or sudo. From the repository:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python arena.py
```

Visit `https://127.0.0.1:8000/admin`. On first start the launcher uses OpenSSL (1.1.1 or later) to create a self-signed certificate and private key in `$LLAMAARENA_DATA/tls/` (default `~/.local/share/llamaarena/tls/`). It reuses this pair across restarts. Before entering your Linux password, trust the **public** `server.crt` through a trusted channel or supply an already trusted certificate. Never distribute `server.key`. The server derives the admin username from its real UID; sessions expire after one hour or a restart.

To use your own certificate and matching unencrypted PEM key:

```sh
.venv/bin/python arena.py --host 0.0.0.0 --port 8443 --ssl-certfile /etc/llamaarena/fullchain.pem --ssl-keyfile /etc/llamaarena/privkey.pem
```

The generated certificate covers localhost, both loopbacks, the machine hostname and the explicit bind address (not a wildcard address). For other public names or addresses, supply a certificate covering the URL clients use. Generated certificates last 365 days: to rotate one, stop the arena, move its `tls` directory aside securely, restart and distribute the new public certificate. An incomplete or invalid pair stops startup instead of falling back to HTTP. This server certificate is separate from each model endpoint’s trusted certificate.

1. Add each model’s display name, provider model ID, endpoint (base URL such as `http://localhost:11434/v1`, or the complete `/chat/completions` URL), and optional bearer key. Use HTTPS for non-local providers.
2. Finalize your roster **before inviting voters**. The first successful round locks it permanently for this database. A failed or partial comparison cannot be voted on.
3. Open `/` to compare answers. The winner and identities are revealed after voting. `/results` shows the last admin-published cumulative vote counts, not live totals.

The leaderboard uses horizontal bars with exact counts. All votes stacks human (green) and agent (orange) votes; the channel filters rank by that channel alone. On `/admin`, **Refresh preview** beside **Publish snapshot** reads all collected votes without changing the public results. Publishing includes all votes committed at publication time, including any received since the preview.

**Replay** displays a random shared prompt and its original anonymous answers without contacting any model. Viewing alone never votes. Choose an answer to cast one additional human ballot per browser per cached comparison, including agent-originated comparisons. Model names are revealed after voting. Returning to a replay shows the saved choice. Replay votes update the private preview immediately and appear in public results only when published; the original ballot is unchanged. The count is the number of eligible saved comparisons (one per completed round, even if prompts repeat). Browser submissions save their prompt and answers only if the participant leaves the clearly labeled sharing checkbox checked; it starts checked. A browser request omitting consent does not share. All successful `/api/rounds` agent submissions are saved for public replay, whether or not they subsequently vote. Never send sensitive content to the agent API. Failed comparisons and historical rounds without saved text are not replayable. An anonymous cookie excludes submissions from the same browser; clearing cookies or using another device removes that distinction.

On `/admin`, **Test model** sends one short chat request using that model’s saved endpoint, provider ID, and key. It may incur provider charges but never creates a round, locks the roster, or changes results. **Edit settings** updates the existing entry. Before the roster locks, all fields are editable; afterward you can still repair the endpoint (it must serve the same model) and rotate or remove its key. Keys are never displayed. Leave the key blank to keep it, or select **Remove saved key** for a keyless provider. When changing an endpoint that has a saved key, explicitly enter its key again or remove it.

### Self-signed HTTPS model endpoints

In **Admin → Edit settings** (or when adding a model), paste the endpoint’s self-signed public certificate or its issuing CA’s public certificate into **Trusted TLS certificate**, including the PEM header and footer. Obtain it from the provider administrator through a trusted channel; do not paste a private key. Save and select **Test model**. Both tests and comparisons use this trust setting for that model only. The URL hostname or IP must still match the certificate, and the certificate must be valid. You can replace the certificate after roster lock or clear the field to restore normal HTTPS verification.

## Agent REST API

**If a test passes but a round fails:** The test asks one model for a one-word reply. A round needs a complete answer from every model. Requests to the same provider origin run one at a time, including across rounds; different origins can run in parallel. Each model gets 180 seconds after it leaves the queue. Set `LLAMAARENA_MODEL_TIMEOUT` (1–3600 seconds) before starting the server to change this. The round deadline, including queue time, is the model count × model timeout + 15 seconds. Set your client and reverse-proxy timeouts accordingly. On failure, match the reference shown in the arena to the server terminal/log for the model name and failure category. No partial round or vote is stored.

Interactive schema: `/docs`; machine-readable schema: `/openapi.json`. No credentials needed to create a round. Each returned token authorizes exactly one ballot for that round. Keep it private.

The browser shows live progress for each anonymous answer slot (queued, querying, retrying, answered, failed); real names are revealed only after voting. The agent API remains synchronous. If a provider returns no visible text and indicates a length limit or reasoning-only output, the arena retries **once** within the original timeout with `max_tokens=2048`. This can incur an additional generation charge. Set `LLAMAARENA_RETRY_TOKENS` (1–4096) to match the provider key’s allowance. Reasoning fields are never substituted for an answer. Both text strings and arrays of text parts are supported.

**Admin → Activity and errors** shows the latest 10,000 events across restarts. Refresh the log, filter by round reference or errors, and page back through older events. It records page and application requests, votes, admin actions, and per-model timing/outcomes, not individual identities, prompts, reasoning, replies, raw provider bodies, or credentials. Static assets and log reads are excluded. Activity before this feature was installed is not backfilled.

```python
import httpx
import ssl
from pathlib import Path

trust = ssl.create_default_context(cafile=str(Path.home()/'.local/share/llamaarena/tls/server.crt'))
with httpx.Client(base_url='https://127.0.0.1:8000', verify=trust, timeout=930) as client:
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

For Qwen3 provider IDs such as `qwen3.5:9b`, a reasoning-only retry also requests `reasoning_effort: "none"`. This asks compatible backends to spend the retry budget on the visible answer. The original prompt and first request are unchanged. The admin log records the requested settings; a backend that ignores them can still exhaust the budget.

## Storage and deployment

SQLite defaults to `~/.local/share/llamaarena/arena.sqlite3`. Set `LLAMAARENA_DATA` to a dedicated owner-only directory (0700) to run a separate competition. Back up this directory securely: it contains provider keys and shared replay content. Prompts and answers are forwarded to model providers; only eligible replay content is saved locally. Replay rows, round mappings, token hashes, votes, timestamps, and published scores persist across restarts.

Run **one process / one worker** per database. Bind directly with a trusted certificate, or put a trusted reverse proxy in front of the loopback listener and verify the upstream certificate. If you launch Uvicorn yourself rather than using `python arena.py`, configure TLS explicitly; automatic certificate generation belongs to the launcher. Set request size, participant access, rate limits and provider spending quotas before exposing inference publicly. The built-in four-round concurrency cap is not a per-user quota. Do not proxy or log Linux passwords, tokens or provider credentials in plaintext across untrusted networks.

## Tests and attribution

Run `.venv/bin/python -m unittest -v`. Integration tests use a local mock provider and mock PAM, so no Linux password or paid model key is needed. Confirm actual PAM login on the deployment host.

The logo and base theme in `static/` come from `keuperj/Llameros`, revision `38c4b4d18d60218ea76771be04fd4dc37930f87e`. Their MIT license is included in `static/LLAMEROS-LICENSE.txt`.

## How LlamaArena works with Llameros

<a href="https://www.llameros.org/"><img src="static/logo.svg" alt="Visit the Llameros project website" width="96" height="96"></a>

[Llameros](https://www.llameros.org/) manages local Ollama models and serves them through an OpenAI-compatible API. LlamaArena handles the comparison: it sends the same prompt to each model and lets people and agents vote on anonymous answers.

To use them together, add the Llameros endpoint, model ID, and API key to the LlamaArena admin roster. You can compare two models served by Llameros or compare one with a model from another provider. Llameros is optional; LlamaArena also works with other OpenAI-compatible endpoints.


## Project links and acknowledgements

[LlamaArena on GitHub](https://github.com/keuperj/LlamaArena) · [Llameros project website](https://www.llameros.org/)

Part of the [LLM-Praxis Research Project](https://www.llm-praxis.de/) · Developed by [Keuper-Labs](https://www.keuper-labs.org/)

Supported by

<img src="static/bmftr.png" height="100" alt="Federal Ministry of Research, Technology and Space"> <img src="static/forschung-an-haw.png" height="100" alt="Forschung an HAW">


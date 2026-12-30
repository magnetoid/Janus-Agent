# Portal mode

Portal mode lets another web app (the *portal*) offer Janus to its signed-in
users. Janus does the thinking. The portal decides what each person may see
and do, and checks every tool call.

It is off by default. When it is on, the process serves portal requests and
nothing else: no messaging platforms, no cron jobs, no terminal, files,
browser, memory, skills or plugins.

What it protects, and what it does not, is in
[SECURITY.md, section 2.7](../SECURITY.md#27-portal-mode).

## How a request travels

1. A person signs in to the portal.
2. The portal's backend signs a short-lived token for that person, the *user
   pass*, and calls Janus with its API key and the pass.
3. Janus checks both, and runs the model with the portal's tools only.
4. For each tool call, Janus calls the portal's MCP server with the same pass.
5. The portal checks the pass, decides what this person may do, and answers.

The browser should talk to the portal, not to Janus: the API key must stay on
the portal's server. Janus sends no CORS headers in this mode.

## Set it up

Use a profile of its own, without cron jobs, plugins or other platforms.

**1. Make a key pair.** The private key stays in the portal.

```bash
openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt -out portal_private.pem
```

```bash
openssl pkey -in portal_private.pem -pubout -out portal_public.pem
```

**2. Set the API key** in the profile's `.env`, at least 16 characters:

```
API_SERVER_KEY=...
```

**3. Add the settings** to the profile's `config.yaml`, at the top level. There
must be only one `portal:` section:

```yaml
portal:
  enabled: true
  host: 127.0.0.1          # put TLS in front of any other address
  port: 8642
  # instructions: |        # optional; replaces the built-in system prompt
  #   You help the staff of a library. Answer in French.
  pass:
    issuer: https://portal.example.com
    audience: janus-portal
    algorithms: [ES256]    # RS*, PS*, ES* or EdDSA; never HS*
    public_key_files: [/etc/janus/portal_public.pem]   # two while you change keys
    leeway_seconds: 0      # up to 60, for clocks that differ
    max_lifetime_seconds: 3600   # a pass that expires later than this is refused
    claims:                # only if your names differ
      user_id: sub
      org_id: org_id
      token_id: jti
      scope_id: scope_id
  mcp:
    url: https://portal.example.com/mcp
    tools: [list_orders, cancel_order]   # exact names; nothing else is offered
    timeout_seconds: 60
  limits:
    concurrent_runs_per_user: 2
    concurrent_runs_total: 20
    run_seconds: 300
    tokens_per_run: 200000
    tokens_per_user_per_day: 1000000
```

The model and its credentials are set as in any profile. A run may take as many
steps as `agent.max_turns` says (90 by default); then it ends with `turn_limit`.

Outside `portal:`, Janus reads only what concerns the model and the process:
`model`, `providers`, `custom_providers`, `fallback*`, `auxiliary`,
`compression`, `prompt_caching`, `bedrock`, `openrouter`, `model_catalog`,
`credential_pool_strategies`, `secrets`, `network`, `logging`, `timezone`, and
`max_turns`, `reasoning_effort` and `api_max_retries` under `agent`. Every other
section of `config.yaml` is ignored in this mode.

**4. Start it** with `janus gateway run`. Janus refuses to start when a setting
is missing, unknown, given twice or unsafe, when the profile has cron jobs,
plugins or another platform, when a main, fallback or auxiliary model is a
local program with tools of its own (such as `copilot-acp`), or when the portal does not offer every tool in the list. It reads
the tool list once, at start: restart after changing a tool's description or
arguments.

To see it work without a portal or a paid model, run from a source checkout:

```bash
python scripts/portal_demo.py
```

## The user pass

A signed JWT with these claims:

| Claim | Required | Meaning |
|---|---|---|
| `iss`, `aud`, `exp` | yes | must match the settings; not expired |
| `sub` | yes | user id |
| `org_id` | yes | organisation id; the same user id in another organisation is another person |
| `jti` | yes | token id |
| `scope_id` | no | not interpreted by Janus; it reaches the portal inside the pass |

Ids are strings of at most 200 characters. Make a new pass for each request or
every few minutes, and let it live a little longer than the longest run you
want: when it expires, the run ends. Janus never renews a pass. It does not
keep a list of used token ids, so a pass can be used until it expires.

## The API

Every route but `/health` needs both headers:

```
Authorization: Bearer <API key>
X-Janus-User-Pass: <user pass>
```

| Route | What it does |
|---|---|
| `POST /v1/runs` | start a run: `input`, optional `session_id`, `instructions` |
| `GET /v1/runs/{id}` | status and result |
| `GET /v1/runs/{id}/events` | the run as server-sent events |
| `POST /v1/runs/{id}/stop` | stop it |
| `GET, POST /api/sessions` | list (`q`, `limit`, `offset`), create (`title`) |
| `GET, DELETE /api/sessions/{id}` | read, delete |
| `GET /api/sessions/{id}/messages` | what was said |
| `POST /api/sessions/{id}/chat` | send `message` and wait for the answer |
| `POST /v1/responses`, `GET, DELETE /v1/responses/{id}` | OpenAI Responses format, not streamed |
| `POST /v1/chat/completions` | OpenAI format, `stream` supported; keeps no session |

- Messages are text only. Images, files and a `tools` field are refused.
- Janus makes all ids. A request cannot choose one.
- One run at a time per session.
- `Idempotency-Key` works per person and route, on routes that start a run,
  until an hour after that run ended or until Janus restarts. After that the
  same key starts a new run.
- When the pass expires during a stream, the last event is an error with the
  code `user_pass_expired`. The result can be read with a new pass.
- A finished run can be read for an hour. Sessions and responses stay until
  they are deleted.

Errors look like `{"error": {"code": "...", "message": "..."}}`:

| Status | Code |
|---|---|
| 401 | `invalid_api_key`, `user_pass_missing`, `user_pass_invalid`, `user_pass_expired` |
| 404 | `not_found`: an unknown id, someone else's id, or an unknown route |
| 409 | `session_busy`, `idempotency_key_reused` |
| 429 | `too_many_runs`, `daily_token_limit`, `run_time_limit`, `token_limit`, `turn_limit` |
| 502 | `model_error`, `run_failed` |
| 503 | `server_busy`, `server_stopping` |

Tokens are counted for every model call, also when the call is dropped, breaks
off and is sent again, or summarises a long conversation. A call that the model
refused, or that never reached it, costs nothing. When the model does not report its use, Janus
counts an estimate: one token for four characters.

A run read through `/v1/runs/{id}` carries the same codes in its `error` field.

## What the portal's MCP server must do

It is a normal MCP server over streamable HTTP, with these rules:

1. **Check the pass on every `tools/call`.** It arrives as
   `Authorization: Bearer <user pass>`. Check signature, issuer, audience and
   expiry again.
2. **Decide by the pass alone.** Take the user and organisation from it, never
   from the arguments: the model writes those, and it can be tricked. An
   argument such as `user_id` must not widen anything.
3. **Answer `initialize` and `tools/list` without a pass.** Janus reads the list
   when it starts, before anyone has signed in. The list must hold no secrets.
4. **Do not redirect.** Janus does not follow redirects.
5. **Expect no repeats.** Janus never sends a failed call again. The model may
   decide to call the tool once more, so an action with side effects should be
   safe to receive twice.
6. **Keep credentials out of answers.** Everything a tool returns is given to
   the model, and is at most 100,000 characters.

Each run opens its own connection. During a run it carries one person's pass.

### Actions that need approval

Do not perform the action. Answer the call with:

```json
{
  "content": [{"type": "text", "text": "Approval needed."}],
  "structuredContent": {
    "approval_required": {"id": "appr-123", "summary": "Cancel order A-1"}
  }
}
```

The run ends with the status `waiting_for_approval`, and the caller gets the
`approval` object with the tool's name added. Only the portal can approve.
Janus has no route for it and does not perform the action later. After the
person approves in the portal, the portal carries out the action itself or
sends a new message in the same session.

## Logs

`logs/portal-audit.jsonl` in the profile has one line per tool call and per
run: user, organisation, session, run, tool, outcome, duration and tokens. It
has no messages, arguments or results. A name that is not on the list is
logged as `null`, because the model could write anything there. Rotate the
file as you like; Janus opens it anew for each line.

In the normal log, lines from outside the portal code keep only their place
and the type of error. Their text is withheld, because it may quote a person.

Conversations are stored in `portal.db` in the profile, readable by the
account that runs Janus. They are not encrypted.

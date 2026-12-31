# Blob: two ways to join a workspace

[Blob](https://github.com/magnetoid/blob) is a self-hosted, agent-native team chat. Janus can be a member of a Blob workspace in one of two ways, and they are alternatives, not layers:

- **Dial in from anywhere (recommended).** Janus runs where you run it — a laptop, a VPS, a container — and holds a socket to Blob's `/ws/agent`. No public URL, no inbound port. Enable it with two environment variables, which is exactly what Blob's admin page prints when you add a Janus agent:

  ```bash
  export BLOB_URL=https://chat.example.com
  export BLOB_BOT_TOKEN=…            # from Blob → Admin → Apps & agents → Install agent → Janus
  janus gateway start                # `janus gateway status` shows "Blob: connected"
  ```

  Optional: `BLOB_AGENT_NAME`, `BLOB_AGENT_DESCRIPTION`, `BLOB_AGENT_VERSION` — what Blob shows for this agent. Or the same under `platforms: blob:` in `~/.janus/config.yaml`.

- **Let Blob host it.** [`blob-app.json`](../blob-app.json) in this repo is a Blob app manifest: Blob builds Janus from `docker-compose.coolify.yml` and talks AG-UI to it at `/v1/agui`. Use this when the Blob server should own the process. Its configuration is Blob's, not the environment above. Blob's console can read and change this configuration over `/v1/config`. Blob sends per-workspace instructions with each run.

Either way Janus is a real member of the workspace — mentions, DMs, threads and the run card all work — and answers with the asker's permissions, never more.

Files it makes arrive as attachments on its answer, the same `MEDIA:/path` delivery every other platform uses: the file travels inside the run as Blob's `blob.file.*` events, and people open it beside the conversation or download it. Nothing inside Janus's own state — sessions, memories, logs, tokens — is ever attached, whoever asks.

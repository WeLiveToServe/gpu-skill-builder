# GPU endpoint tools over MCP

Install the project requirements in a virtual environment. The server uses
the Python MCP SDK 1.x FastMCP interface. Replace example paths with absolute
paths to that environment and checkout. The checked-in `.mcp.json` assumes
a project-root working directory with the environment activated.

## Codex

Add an entry to `~/.codex/config.toml` as described in the [Codex MCP reference](https://developers.openai.com/codex/mcp/).

```toml
[mcp_servers.gpu-skill-builder]
command = "/absolute/path/to/gpu-skill-builder/.venv/bin/python"
args = ["/absolute/path/to/gpu-skill-builder/goose_skill_server.py"]
tool_timeout_sec = 600
```

## Antigravity

Merge this entry into `~/.gemini/config/mcp_config.json`. See the
[Antigravity MCP reference](https://antigravity.google/docs/mcp/).

```json
{
  "mcpServers": {
    "gpu-skill-builder": {
      "command": "/absolute/path/to/gpu-skill-builder/.venv/bin/python",
      "args": ["/absolute/path/to/gpu-skill-builder/goose_skill_server.py"]
    }
  }
}
```

## Operation

The default server allows planning. Use `gpu_catalog` and `gpu_quote` with
`modal`, `T4` and `google/gemma-2-2b-it` as an offline smoke test. Rates are
catalog estimates. DigitalOcean sizes require a provider read. The optional
[agent skill](skills/gpu-endpoint/SKILL.md) describes the workflow.

For paid use, install the durable cleanup and launch guards first. Configure
credentials outside chat, check the spend limit, and supervise
`python gpu_monitor_daemon.py --cleanup-only` under the same account and home.
Append `"--allow-provisioning"` to the local stdio server arguments only
for a trusted agent. Keep client approvals enabled. A tool confirmation
parameter cannot establish human consent on its own.

1. Check `gpu_leases` for existing receipts and a fresh worker heartbeat.
2. Ask for approval of the provider, model, hardware, name, lifetime, estimated
   spend and planned release. Pass the quote's estimate as `approved_estimate_usd`
   and `confirm=true` to `gpu_provision` with the same request.
3. On an unverified endpoint, check `gpu_status` for the original provider,
   instance ID and model. Probing can wake a deployment. Never automatically
   retry a create. Check inventory if a provider response was lost.
4. For an approved stop, call `gpu_release` with the exact provider,
   instance ID, lease ID and `confirm=true`. Check remaining receipts and
   provider inventory. A pending cleanup can still incur charges.

With no lease backend, mutation calls fail closed. A worker heartbeat is
evidence of recent activity, not an uptime guarantee. The optional
`--transport sse` and `--transport streamable-http` modes are restricted to
loopback and cannot enable paid operations. Keep stdio servers alive for
the lifetime of any process-owned SSH forwards.

## Other clients

### 1. Goose

**Config file:** `%APPDATA%\Block\goose\config\config.yaml` (Windows) or `~/.config/goose/config.yaml`

```yaml
extensions:
  gpu_skill_builder:
    enabled: true
    type: stdio
    name: gpu_skill_builder
    display_name: GPU Skill Builder
    description: Provision GPU instances and get OpenAI-compatible endpoints via gpu-skill-builder
    cmd: python
    args:
      - /absolute/path/to/gpu-skill-builder/goose_skill_server.py
    envs: {}
    bundled: false
    timeout: 300
```

**Verify:**
```bash
GOOSE_PROVIDER=openai GOOSE_MODEL="google/gemma-4-31B-it" OPENAI_API_KEY=dummy \
  OPENAI_HOST=http://127.0.0.1:18000 \
  goose run --no-session --text "List the tool names available to you." --quiet
# Should include: gpu_skill_builder__gpu_provision
```

---

### 2. Claude Code

**Config file:** `.mcp.json` at project root (committed).

`.mcp.json`:
```json
{
  "mcpServers": {
    "gpu-skill-builder": {
      "command": "python",
      "args": ["/absolute/path/to/gpu-skill-builder/goose_skill_server.py"]
    }
  }
}
```

Review and enable only the intended server. Verify discovery with
`gpu_catalog` before requesting any live operation.

### 3. OpenCode

**Config file:** `~/.config/opencode/opencode.json`

Add to your existing `opencode.json` under the `"mcp"` key:

```json
{
  "mcp": {
    "gpu-skill-builder": {
      "type": "local",
      "command": ["python", "/absolute/path/to/gpu-skill-builder/goose_skill_server.py"],
      "enabled": true,
      "timeout": 300000
    }
  }
}
```

**Verify:**
```bash
opencode mcp list
# Should show: gpu-skill-builder
```

---

### 4. Cursor

**Config file:** `.cursor/mcp.json` in your project root (Cursor picks it up automatically).

```json
{
  "mcpServers": {
    "gpu-skill-builder": {
      "command": "python",
      "args": ["/absolute/path/to/gpu-skill-builder/goose_skill_server.py"]
    }
  }
}
```

After adding, open Cursor Settings → MCP → verify `gpu-skill-builder` shows as connected.

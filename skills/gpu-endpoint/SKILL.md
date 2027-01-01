---
name: gpu-endpoint
description: Quote, start, verify, recover or release a temporary GPU inference endpoint through the gpu-skill-builder MCP server. Use when someone requests hosted model inference or a GPU rental quote.
---

# Temporary GPU endpoints

Use the local MCP tools. If unavailable, report which tool is missing and
refer to the repository's MCP_AGENTS.md. Never enable paid access yourself.

1. Clarify the model, provider, lifetime and intended data. Use `gpu_catalog`
   to choose a fitting pair. Obtain `gpu_quote` and report the hourly price,
   hours, estimate, configured limit result and cleanup plan. A quote ends here.
2. Before renting, check `gpu_leases` for existing work and a live worker.
   Obtain explicit approval for the precise provider, model, hardware, name,
   hours, estimate and release timing. Requote changes. Stop on uncertainty.
3. Call `gpu_provision` once with those values, `confirm=true` and the
   exact `approved_estimate_usd`. Record the provider, instance ID, lease ID
   and expiry. If interrupted, recover IDs with `gpu_leases` and check provider
   inventory. Never create a second allocation as a recovery step.
4. Use `gpu_status` only on that approved allocation. Probes can incur charges.
   Hand off the endpoint only after `verified-ready` for the requested model.
   Keep local tunnels open. Never send private data, change providers or
   fall back to a paid service without approval. Keep credentials out of chat.
5. At the approved stop point call `gpu_release` with the matching provider,
   instance ID, lease ID and `confirm=true`. Without release approval, ask
   first. Recheck receipts and provider inventory. Surface any unresolved
   charge risk and deadline. Never stop someone else's resource.

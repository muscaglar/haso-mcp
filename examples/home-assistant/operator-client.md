# Pointing an MCP client at the operator mount

`/operator/mcp` is the read-only mount for the person who looks after the house: a coding assistant or
any other MCP-capable client can look at the registry, at history and at the audit trail through it, and
can change nothing. It has no tool that acts, and no executor behind it (`docs/ARCHITECTURE.md` section 7).

1. Give the client its OWN key: `haso-mcp keygen`, then an entry of `kind: operator` with
   `scopes: [operator:read]` in clients.yaml (`laptop` in `examples/clients.yaml`). A voice key is answered
   403 here, and an operator key is answered 403 on `/voice/mcp`.
2. Add the server to the client's MCP configuration. Most clients read a JSON file of this shape; the
   transport is streamable HTTP, and the key travels in the `Authorization` header:

   ```json
   {
     "mcpServers": {
       "elm-cottage": {
         "type": "http",
         "url": "http://127.0.0.1:8765/operator/mcp",
         "headers": {
           "Authorization": "Bearer REPLACE_WITH_THE_OPERATOR_KEY"
         }
       }
     }
   }
   ```

   Some clients call the type `streamable-http`, or work it out from `url` alone.
   v0.1 listens on loopback only, so the client runs on the machine that runs haso-mcp (or reaches it
   through an SSH tunnel: `ssh -L 8765:127.0.0.1:8765 the-server`). Keep the file that holds the key
   readable by you alone, and out of any repository.
3. Ask. The tools are `registry_list`, `entity_get`, `history`, `logbook`, `system_log`, `audit_tail` and
   `policy_explain` (`docs/CONTRACTS.md` section 3.2):

   - "Which entities are in the kitchen, and what are their `platform` and `unique_id`?" That is how
     clients.yaml and policy.yaml name things.
   - "Why was the lounge blind refused for kitchen-node?" `policy_explain` gives the TRUE reason and the
     rule per entity; it evaluates only.
   - "What did lounge-node do yesterday evening?" `audit_tail`.
   - "When did the hallway light last change?" `history`.

What comes back passes an attribute allow-list and is redacted. Text a third party wrote (logbook and
system-log messages, media titles) arrives marked `"untrusted": true`, which tells the client's model to
read it as data; `audit_tail` masks what a person said. The history of people, device trackers, zones,
alarm panels and phone-app sensors is not served. To take the access away again, delete the client's
entry from clients.yaml: it stops working within seconds.

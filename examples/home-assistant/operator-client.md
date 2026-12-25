# Pointing an MCP client at the operator mount

`/operator/mcp` is the read-only mount for the person who looks after the house: a coding assistant or
any other MCP-capable client can look at the registry, at history and at the audit trail through it, and
can change nothing. It has no tool that acts, and no executor behind it (`docs/ARCHITECTURE.md` section 7).

1. Give the client its OWN key: `haso-mcp keygen`, then an entry of `kind: operator` with
   `scopes: [operator:read]` in clients.yaml (`laptop` in `examples/clients.yaml`). A voice key is answered
   403 here, and an operator key is answered 403 on `/voice/mcp`. Leave `operator:transcripts` out: it
   adds what people SAID to `audit_tail`, which diagnostics do not need (see the last paragraph).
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
   The server listens on loopback only, by design, so the client runs on the machine that runs haso-mcp,
   or reaches it through SSH, which takes a login on that machine: `ssh -L 8765:127.0.0.1:8765 the-server`.
   Keep the file that holds the key readable by you alone, and out of any repository.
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
read it as data. The history of people, device trackers, zones, alarm panels and phone-app sensors is not
served. To take the access away again, delete the client's entry from clients.yaml: it stops working
within seconds.

What people said to the house, dictated into a note or searched for is personal, and a key with
`operator:read` alone is not handed the words: `audit_tail` serves those records with
`"text_withheld": true` and the `text_digest`, which still tells equal sentences apart from different ones.
Know the limit before you hand the key to a tool you do not fully trust: the digest is an unsalted SHA-256,
so a short or guessable sentence, such as a one-word notes search, can be confirmed by guessing
(`docs/CONTRACTS.md` section 9). When an investigation needs the words, add `operator:transcripts` beside
`operator:read` on the entry (the text then arrives masked for token-shaped content, and untrusted), and
delete it again afterwards (`docs/CONTRACTS.md` section 3.2, `docs/RUNBOOK.md` section 2).

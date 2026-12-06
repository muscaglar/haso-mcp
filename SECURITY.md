# Security policy

haso-mcp stands between voice clients and a house: a way round its policy is a security problem. What the
server defends against, and what it does not: [`docs/SECURITY-MODEL.md`](docs/SECURITY-MODEL.md).

**Report it privately.** On the repository's page: Security -> Report a vulnerability
(<https://github.com/muscaglar/haso-mcp/security/advisories/new>). Please open no public issue for it.

**Include** the commit you ran, the call or request you made, the lines of `clients.yaml` and `policy.yaml`
that matter, what you expected and what happened. Leave out whatever identifies your own house: replace
entity ids, names, addresses and keys by made-up ones.

**Supported** is the latest commit of `main`. There is one maintainer and no promised response time.

**Not a finding:** the keys in `src/haso_house/testing/` (which `haso-mcp-demo serve` prints) and the hashes in
`tests/fixtures/` are published test keys, and every hash in `examples/` is a placeholder that authenticates nobody.

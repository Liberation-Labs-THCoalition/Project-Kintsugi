# Kintsugi

**Self-Evolving AI Infrastructure for Community Organizations**

An AI architecture that can modify itself while maintaining ethical alignment. Built for mutual aid networks, nonprofits, cooperatives, and advocacy groups.

---

## The Core Innovation: Safe Self-Modification

Most AI systems are static—trained once, deployed forever. Kintsugi is different. It can:

- **Evolve its own decision weights** based on real-world outcomes
- **Fork shadow copies** to test changes before applying them
- **Graduate changes through a 5-stage deployment pipeline** before reaching production
- **Detect value drift** and auto-correct toward its ethical baseline
- **Learn from stakeholder feedback** while requiring consensus for major changes
- **Preserve useful signal from failed experiments** via rejected-edit buffers
- **Bound the magnitude of any single change** via edit budgets

All self-modification happens within safety guardrails. The system literally cannot evolve away from its core values.

### How It Works

```
                         ┌─────────────┐
                         │   Proposal   │ ← Edit budget bounds magnitude
                         └──────┬───────┘
                                │
                    ┌───────────▼───────────┐
                    │   SANDBOX             │ ← Synthetic workload
                    └───────────┬───────────┘
                                │ pass
                    ┌───────────▼───────────┐
                    │   SHADOW              │ ← Real workload, no user impact
                    └───────────┬───────────┘
                                │ pass (catches 40% more regressions)
                    ┌───────────▼───────────┐
                    │   GATED               │ ← Human approval required
                    └───────────┬───────────┘
                                │ approved
                    ┌───────────▼───────────┐
                    │   MONITORED           │ ← Auto-rollback triggers
                    └───────────┬───────────┘
                                │ stable
                    ┌───────────▼───────────┐
                    │   PROMOTED            │ ← Golden trace recorded
                    └───────────────────────┘

  Failure at any stage → ROLLBACK (useful signal → rejected-edit buffer)
```

**Staged Deployment Pipeline**: Every modification passes through five stages of increasing commitment. Sandbox tests against synthetic workload. Shadow runs against real workload without affecting users. Gated requires human approval. Monitored runs in production with automatic rollback triggers. Only after passing all stages does a modification become permanent. Research shows this catches 40% more regressions than sandbox alone.

**Edit Budget**: Inspired by SkillOpt (Microsoft, 2026), each proposal's mutation magnitude is measured and bounded. This prevents runaway self-modification — the system can only change a little at a time, like a learning rate for behavior.

**Rejected-Edit Buffer**: When a modification fails, any useful signal it contained is preserved. Future proposals can draw from previously rejected rules that showed partial improvement, preventing catastrophic forgetting.

**Drift Detection**: Continuous monitoring compares current behavior against the ethical baseline. If the system starts drifting from its values, it auto-corrects.

**Consensus Requirements**: Major changes require approval from multiple stakeholders. The AI can't unilaterally modify its own ethics.

---

## Ethical Framing Engine (EFE)

Every decision passes through explicit ethical reasoning:

| Weight | Purpose |
|--------|---------|
| **Risk** | How much uncertainty can we accept? |
| **Ambiguity** | How do we handle incomplete information? |
| **Epistemic** | What don't we know that we don't know? |

These weights are:
- **Tunable per organization** (mutual aid vs. financial services have different risk profiles)
- **Auto-optimized** from outcome feedback using gradient descent, evolutionary algorithms, or Bayesian optimization
- **Bounded by hard limits** that cannot be exceeded regardless of optimization pressure

---

## Why This Matters

Most AI infrastructure assumes profit-driven deployment. Kintsugi assumes you're building for:

- **Mutual aid networks** coordinating community resources
- **Nonprofit organizations** managing grants and donor relationships
- **Worker cooperatives** practicing democratic governance
- **Advocacy groups** protecting vulnerable communities

Every architectural decision reflects these values. The system is designed to serve communities, not extract from them.

---

## Architecture Overview

### Memory System (3-Stage Pipeline)
```
Raw Input → Extraction → Significance Scoring → Hybrid Retrieval
```
- Temporal awareness with decay modeling
- Spaced retrieval for important information
- Per-organization isolation

### 25 Skill Chips

Domain-specific handlers with built-in ethical guardrails. **What's real today:** most chips run on sample data until
they're connected to an organization's own systems, and every response from one of those begins with a *Sample mode*
notice. The community-aid chips that people may reach in an emergency (rapid response, crisis, housing, know your
rights, food, mutual aid, redistribution, solidarity economy) and the bash executor say only what they did: nothing
invented, nothing claimed sent, and only the contacts a deployment configures (else 211). See
`kintsugi/skills/honesty.py`.

| Domain | Skills |
|--------|--------|
| **Core Operations** | Grant Hunter, Finance Assistant, Content Drafter, Impact Auditor, Institutional Memory, Volunteer Coordinator |
| **Programs & People** | Donor Stewardship, Event Planner, Board Liaison, Member Services, Program Evaluator, Staff Onboarding |
| **Community Aid** | Mutual Aid Coordinator, Crisis Response, Know Your Rights, Housing Navigator, Food Access, Coalition Builder, Rapid Response, Resource Redistribution, Solidarity Economy, Community Asset Mapper |

### Multi-Platform Integration
- **Slack** — Full bot with blocks UI
- **Discord** — Bot with cogs and rich embeds
- **WebChat** — Embeddable widget
- **Email** — IMAP/SMTP with notification scheduling

### Enterprise Features
- **Multi-tenancy**: ROW_LEVEL, SCHEMA, or DATABASE isolation
- **Plugin system**: Sandboxed execution with security policies
- **Deployment tiers**: SEED (laptop) → SPROUT → GROVE → FOREST (full cluster)

---

## Quick Start

```bash
# Clone
git clone https://github.com/Liberation-Labs-THCoalition/Project-Kintsugi.git
cd Project-Kintsugi

# Install (no database required — persistent memory activates automatically
# when PostgreSQL is reachable)
pip install -e .

# Every route except /api/health needs a per-org API key. Mint the first admin
# key from the CLI; it is shown once, and only its hash is stored.
kintsugi keys create --org my-org --role admin --label "first admin"
export KINTSUGI_KEY=kin_...        # the key the command printed

kintsugi serve
# → API docs are off by default (they list every route); set PUBLIC_DOCS=1 to enable
# → Local development only: KINTSUGI_AUTH_DISABLED=1 serves loopback clients without a key

# Minimal deployment (SQLite, no external deps)
docker compose -f docker-compose.seed.yml up

# Full stack (PostgreSQL + pgvector + Redis). Both listen on loopback only, and
# compose won't start until their passwords are set (URL-safe characters; .env
# is git-ignored; see the top of docker-compose.yml)
echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> .env
echo "REDIS_PASSWORD=$(openssl rand -hex 24)" >> .env
docker compose up
```

### Framework API in 30 seconds

```bash
AUTH="Authorization: Bearer $KINTSUGI_KEY"

# Spawn an agent from a personality config (in your key's org; the key decides the org)
curl -X POST localhost:8000/api/v1/agents -H "$AUTH" -H 'content-type: application/json' \
     -d '{"personality": "guardian"}'

# Start a conversation
curl -X POST localhost:8000/api/v1/sessions -H "$AUTH" -H 'content-type: application/json' \
     -d '{"personality": "default"}'
curl -X POST localhost:8000/api/v1/sessions/<id>/messages -H "$AUTH" \
     -H 'content-type: application/json' \
     -d '{"message": "find grants for our food justice program"}'

# Watch your org's events live (an admin key sees its own org's; the operator
# key sees every org's: see Keys below)
curl -N -H "$AUTH" localhost:8000/api/v1/events/stream

# Attach a running Oracle harness (every agent response gets reviewed).
# Destinations are configured server-side, by name, and must be https (or http
# to loopback); the API selects a name and can never supply a URL.
#   ORACLE_HOOK_ENDPOINTS='{"oracle": "https://oracle-host:9443/api/v1/review"}'
curl -X PUT localhost:8000/api/v1/oracle/endpoint -H "$AUTH" \
     -H 'content-type: application/json' -d '{"name": "oracle"}'
```

Keys: `kintsugi keys list` shows ids and prefixes (never the key); `kintsugi keys
revoke <id>` stops a key at once. Admin keys can change Oracle settings, load
plugins, reload personalities, initialise orgs and read the event stream; member
keys work within their own org. The dashboard and the event stream show an
admin key its own org only. An *operator* key is an admin key named by id in
`KINTSUGI_OPERATOR_KEYS` (comma-separated ids from `kintsugi keys list`; unset
by default: no operator), and only it sees every org there, and the events and
Oracle verdicts that belong to no org. It stays an admin key. Other admin keys
of its org are not operators, nor is any key minted later, so cross-org power
attaches to keys you can see, audit and revoke (Vera's review, 2026-11-21):
revoking an operator key refuses its next request at once, but an event stream
it already has open keeps running until it disconnects (closing open streams on
revoke is the next branch's work). A revoke from the command line reaches a
running server when it next reads the key file. A listed id that is no key, a member
key, revoked, malformed or on more than one record grants nothing; the server
logs it at startup, and logs each operator key too. The older
`KINTSUGI_OPERATOR_ORG`, which made every admin key of one org the operator, is
retired: with it set, even empty, Kintsugi refuses to start and says what to set
instead.

```bash
kintsugi keys create --org ops --role admin --label operator   # prints its id
echo "KINTSUGI_OPERATOR_KEYS=<that id>" >> .env
```

The dashboard is admin-only; a browser cannot
add a Bearer header to page loads, so with auth on it needs a proxy that adds
one (or `KINTSUGI_AUTH_DISABLED=1` on loopback, for local use).

Agent personalities (EFE weights, skill allow/deny, Oracle mode) are
YAML/TOML files in `kintsugi/config/personalities/`. See
`ARCHITECTURE.md` §VIII for the service framework design.

---

## Project Stats

- **~77,000 lines** of Python
- **600+ tests** across all modules
- **5 development phases** complete
- **4 organizational templates**: mutual aid, nonprofit 501(c)(3), cooperative, advocacy

---

## Values Configuration

Organizations define their ethical constraints in `VALUES.json`:

```json
{
  "beliefs": {
    "community_first": true,
    "profit_seeking": false,
    "transparency_default": true
  },
  "constraints": {
    "never_share_pii_externally": true,
    "require_consent_for_data_use": true,
    "prioritize_vulnerable_populations": true
  }
}
```

The system enforces these at runtime. They're not suggestions—they're hard constraints that self-modification cannot override.

---

## MCP Server

Plug Kintsugi into any MCP-compatible runtime -- Claude Code, Claude Desktop, Hermes, or any client that speaks the Model Context Protocol. The MCP server exposes Kintsugi's BDI agent, ethical gates, and skill routing as standard tools without replacing your existing workflow.

### Setup

Add to your `.claude/mcp.json` (or equivalent MCP client config):

```json
{
  "mcpServers": {
    "kintsugi": {
      "command": "python",
      "args": ["-m", "kintsugi.mcp_server", "--org-id", "<your-org-uuid>"]
    }
  }
}
```

Requires the MCP SDK: `pip install mcp`

### Tools

| Tool | Description |
|------|-------------|
| `kintsugi_ask` | Route a message through BDI agent with ethical gates, PII redaction, and skill routing |
| `kintsugi_plan` | Generate EFE-scored action candidates ranked by risk, ambiguity, and epistemic value |
| `kintsugi_memory` | Query organizational memory for past interactions, decisions, and learned patterns |
| `kintsugi_skills` | List available skill chips with domains and capabilities |
| `kintsugi_health` | Agent health check -- drift detection, belief coherence, active desires |

### Resources

The server also exposes MCP resources:

- `kintsugi://<org-id>/beliefs` -- Active beliefs (constraints and learned patterns)
- `kintsugi://<org-id>/desires` -- Mission goals and priorities

### For AI Clients

If you are an AI connecting to this MCP server, read [`AGENT.md`](AGENT.md) for tool usage instructions, discipline gate behavior, and hard constraints.

---

## Built By

**[Liberation Labs / TH Coalition](https://github.com/Liberation-Labs-THCoalition)**

Infrastructure for the movement. Built by humans and AI working as equals.

---

## License

Kintsugi is public source under the **Hippocratic License 3.0** with the HL3-CL, HL3-ECO, HL3-MEDIA, HL3-MIL, HL3-SV and HL3-XUAR modules, plus the Liberation Labs **AI Welfare (SAFE-AI)** module, developed in collaboration with Dwayne Wilkes's SAFE-AI License framework. HL3-CL makes Kintsugi copyleft: derivative works must be licensed under the same conditions (section 8.3 of the HL3 text). The full terms are in [LICENSE.md](LICENSE.md); commercial use is covered by [LICENSE-COMMERCIAL-ADDENDUM.md](LICENSE-COMMERCIAL-ADDENDUM.md).

The Hippocratic License is not an OSI-approved open-source licence: it adds use restrictions. Third-party code bundled in this repository is listed, with its own licence, in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

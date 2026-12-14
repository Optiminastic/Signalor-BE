"""
Connectors: other products (Webflow, Notion, Google Docs, HubSpot, ...) reached
through one provider, so each needs no OAuth flow of its own.

- ``provider``: the ``ConnectorProvider`` port and its Composio adapter. Composio
  holds every OAuth token; Signalor stores none.
- ``service``: what the Integrations screen and the agent do, always for one
  brand's own connections.

See ``docs/implementation/PHASE_2_AGENT_RUNS.md`` (3.9).
"""

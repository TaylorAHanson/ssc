"""Web lookup tool (Databricks docs search that also reads the best approved pages).

This tool lets the agent answer product/how-to questions by consulting
official documentation. It is gated by the ``web_search`` feature flag
and constrained to an operator-controlled domain allowlist with SSRF
protections. See ``app.tools.web._common`` for the shared safety layer.
"""

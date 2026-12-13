"""
vortex2 — VORTEX AI 2.0 Quantitative Platform Package.

Architecture enforces strict isolation between:
  - storage & ingestion (vortex2.storage, vortex2.data)
  - canonical features & labels (vortex2.features)
  - security & governance (vortex2.security)
  - benchmarks (vortex2.benchmarks)

Execution remains permanently locked via app.execution_lock and
vortex2.security.execution_firewall.
"""

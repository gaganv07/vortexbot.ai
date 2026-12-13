# AI/ML & Quantitative Research Architecture

## Core Principles
1. **Strict Chronological Isolation:** All feature generation, labeling, walk-forward validation, and holdout testing enforce causal ordering with no future leakage.
2. **Frozen Research Preservation:** `vortex2/strategies/asymmetric_opportunity/hypotheses.py` (SHA-256 `4ad2373dc37209cdf94b85359acbc3ee41ff87baecd518952476a899c735621b`) and Phase 49–73 research outputs are preserved unmodified.
3. **Broker-Independent Execution Simulation:** `ShadowExecutionSimulator` exercises the full 15-stage order intent lifecycle (`CREATED` -> `VALIDATED` -> `RISK_APPROVED` -> `DUPLICATE_CHECKED` -> `FIREWALL_CHECKED` -> `SHADOW_ROUTED` -> `SIM_SENT` -> `SIM_ACKED` -> `SIM_PARTIAL_FILL` / `SIM_FILLED` / `SIM_REJECTED` -> `RECONCILED` -> `AUDIT_LOGGED` -> `CLOSED`).
4. **Honest Qualification Gate:** `LIVE_STRATEGY_QUALIFICATION_STATUS = "NO_ROBUST_EDGE_FOUND_0_OF_7"`. No model or strategy is promoted to live trading without independent out-of-sample, cost-stressed qualification.

"""
vortex2/multi_account/execution_lifecycle.py — 15-Stage Shadow Order Intent Lifecycle

Wired directly to the atomic PortfolioRiskLedger:
- Reserves risk atomically before accepting an intent (concurrency-safe).
- Releases reservation on duplicate rejection, disconnect cancellation, or broker rejection.
- Converts reservation to actual open risk on full or partial fills.
- Supports partial exits and full exits to release open risk.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from app.execution_lock import (
    HARD_DISARMED,
    LIVE_TRADING_ENABLED,
    ORDER_EXECUTION_ENABLED,
    SHADOW_ONLY,
)
from vortex2.multi_account.account_management import AccountProfile
from vortex2.multi_account.broker_adapter import BrokerAdapter, BrokerTick
from vortex2.multi_account.portfolio_risk import (
    MultiAccountPortfolioRiskManager,
    PortfolioRiskDecision,
)
from vortex2.security.execution_firewall import STAGE2_PERMANENTLY_DISARMED


class OrderIntentStage(str, Enum):
    CREATED = "CREATED"
    VALIDATED = "VALIDATED"
    RISK_APPROVED = "RISK_APPROVED"
    DUPLICATE_CHECKED = "DUPLICATE_CHECKED"
    FIREWALL_CHECKED = "FIREWALL_CHECKED"
    SHADOW_ROUTED = "SHADOW_ROUTED"
    SIM_SENT = "SIM_SENT"
    SIM_ACKED = "SIM_ACKED"
    SIM_PARTIAL_FILL = "SIM_PARTIAL_FILL"
    SIM_FILLED = "SIM_FILLED"
    SIM_REJECTED = "SIM_REJECTED"
    RECONCILED = "RECONCILED"
    AUDIT_LOGGED = "AUDIT_LOGGED"
    CLOSED = "CLOSED"
    CANCELLED = "CANCELLED"


@dataclass
class OrderIntent:
    intent_id: str
    idempotency_key: str
    account_id: str
    canonical_symbol: str
    direction: str  # "BUY" | "SELL"
    stop_distance_price: float
    take_profit_distance_price: float
    magic_number: int
    stage: OrderIntentStage = OrderIntentStage.CREATED
    volume: float = 0.0
    filled_volume: float = 0.0
    requested_price: float = 0.0
    fill_price: float = 0.0
    slippage_price: float = 0.0
    estimated_risk_usd: float = 0.0
    estimated_swap_cost_usd: float = 0.0
    rejection_reason: str = ""
    stage_history: List[Tuple[str, str]] = field(default_factory=list)
    created_at_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def transition(self, next_stage: OrderIntentStage, note: str = "") -> None:
        self.stage = next_stage
        ts = datetime.now(timezone.utc).isoformat()
        self.stage_history.append((next_stage.value, f"{ts} {note}".strip()))


class DuplicateOrderGuard:
    """Blocks duplicate order intents by idempotency key or active symbol/direction window."""

    def __init__(self, cooldown_seconds: float = 60.0) -> None:
        self.cooldown_seconds = float(cooldown_seconds)
        self._seen_keys: Set[str] = set()
        self._recent_tuples: Dict[Tuple[str, str, str, int], datetime] = {}

    def check_and_register(
        self,
        *,
        idempotency_key: str,
        account_id: str,
        canonical_symbol: str,
        direction: str,
        magic_number: int,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        now = now_utc or datetime.now(timezone.utc)
        if idempotency_key in self._seen_keys:
            return False, f"DUPLICATE_IDEMPOTENCY_KEY:{idempotency_key}"

        sig = (account_id, canonical_symbol.upper(), direction.upper(), int(magic_number))
        prev = self._recent_tuples.get(sig)
        if prev is not None and (now - prev) < timedelta(seconds=self.cooldown_seconds):
            return False, f"DUPLICATE_COOLDOWN_ACTIVE:{sig}"

        self._seen_keys.add(idempotency_key)
        self._recent_tuples[sig] = now
        return True, "OK"


class OrderIntentManager:
    """Manages active and historical OrderIntent objects."""

    def __init__(self) -> None:
        self._intents: Dict[str, OrderIntent] = {}

    def create_intent(
        self,
        *,
        account_id: str,
        canonical_symbol: str,
        direction: str,
        stop_distance_price: float,
        take_profit_distance_price: float,
        magic_number: int,
        idempotency_key: Optional[str] = None,
        intent_id: Optional[str] = None,
    ) -> OrderIntent:
        iid = intent_id or f"intent_{uuid.uuid4().hex[:12]}"
        idem = idempotency_key or f"{account_id}:{canonical_symbol}:{direction}:{uuid.uuid4().hex[:8]}"
        intent = OrderIntent(
            intent_id=iid,
            idempotency_key=idem,
            account_id=account_id,
            canonical_symbol=canonical_symbol.upper(),
            direction=direction.upper(),
            stop_distance_price=float(stop_distance_price),
            take_profit_distance_price=float(take_profit_distance_price),
            magic_number=int(magic_number),
        )
        intent.transition(OrderIntentStage.CREATED, "intent_created")
        self._intents[iid] = intent
        return intent

    def get(self, intent_id: str) -> Optional[OrderIntent]:
        return self._intents.get(intent_id)

    def all_intents(self) -> List[OrderIntent]:
        return list(self._intents.values())


class ExecutionAuditLogger:
    """Append-only JSONL execution audit logger (never writes secrets)."""

    def __init__(self, log_path: Optional[Path] = None) -> None:
        self.log_path = Path(log_path) if log_path else None
        self.records: List[Dict[str, Any]] = []

    def log_intent(self, intent: OrderIntent) -> Dict[str, Any]:
        record = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "intent_id": intent.intent_id,
            "idempotency_key": intent.idempotency_key,
            "account_id": intent.account_id,
            "canonical_symbol": intent.canonical_symbol,
            "direction": intent.direction,
            "stage": intent.stage.value,
            "volume": intent.volume,
            "filled_volume": intent.filled_volume,
            "requested_price": intent.requested_price,
            "fill_price": intent.fill_price,
            "slippage_price": intent.slippage_price,
            "estimated_risk_usd": intent.estimated_risk_usd,
            "estimated_swap_cost_usd": intent.estimated_swap_cost_usd,
            "rejection_reason": intent.rejection_reason,
            "shadow_only": True,
        }
        self.records.append(record)
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record


class ShadowExecutionSimulator:
    """
    Exercises the full 15-stage shadow order lifecycle with atomic PortfolioRiskLedger
    reservations, fill commits, cancellation releases, and exit reconciliation.
    """

    def __init__(
        self,
        risk_manager: MultiAccountPortfolioRiskManager,
        duplicate_guard: Optional[DuplicateOrderGuard] = None,
        intent_manager: Optional[OrderIntentManager] = None,
        audit_logger: Optional[ExecutionAuditLogger] = None,
    ) -> None:
        self.risk_manager = risk_manager
        self.duplicate_guard = duplicate_guard or DuplicateOrderGuard()
        self.intent_manager = intent_manager or OrderIntentManager()
        self.audit_logger = audit_logger or ExecutionAuditLogger()

    @staticmethod
    def _assert_locks() -> None:
        if not (
            HARD_DISARMED
            and SHADOW_ONLY
            and (not ORDER_EXECUTION_ENABLED)
            and (not LIVE_TRADING_ENABLED)
            and STAGE2_PERMANENTLY_DISARMED
        ):
            raise RuntimeError("Execution firewall invariant broken")

    def execute_shadow_intent(
        self,
        *,
        profile: AccountProfile,
        adapter: BrokerAdapter,
        canonical_symbol: str,
        direction: str,
        stop_distance_price: float,
        take_profit_distance_price: float,
        idempotency_key: Optional[str] = None,
        intent_id: Optional[str] = None,
        holding_days: float = 0.0,
        entry_weekday_utc: int = 0,
        account_currency_rate: float = 1.0,
        require_swap_spec: bool = False,
        simulate_partial_fill_ratio: float = 1.0,
        simulate_rejection_reason: str = "",
        simulate_cancel: bool = False,
        simulate_slippage_price: float = 0.0,
        equity_mismatch_blocked: bool = False,
    ) -> OrderIntent:
        self._assert_locks()
        intent = self.intent_manager.create_intent(
            account_id=profile.account_id,
            canonical_symbol=canonical_symbol,
            direction=direction,
            stop_distance_price=stop_distance_price,
            take_profit_distance_price=take_profit_distance_price,
            magic_number=profile.magic_number,
            idempotency_key=idempotency_key,
            intent_id=intent_id,
        )

        # Stage 2: VALIDATED
        if not profile.enabled or direction.upper() not in ("BUY", "SELL"):
            intent.rejection_reason = "INVALID_INTENT_OR_ACCOUNT_DISABLED"
            intent.transition(OrderIntentStage.SIM_REJECTED, intent.rejection_reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent
        intent.transition(OrderIntentStage.VALIDATED)

        # Stage 3: RISK_APPROVED + Atomic Ledger Reservation
        snap = adapter.get_account_snapshot()
        spec = adapter.get_symbol_spec(canonical_symbol)
        tick: Optional[BrokerTick] = adapter.get_tick(canonical_symbol)
        decision: PortfolioRiskDecision = self.risk_manager.evaluate_trade(
            account_id=profile.account_id,
            snapshot=snap,
            spec=spec,
            tick=tick,
            stop_distance_price=stop_distance_price,
            direction=direction,
            holding_days=holding_days,
            entry_weekday_utc=entry_weekday_utc,
            account_currency_rate=account_currency_rate,
            require_swap_spec=require_swap_spec,
            equity_mismatch_blocked=equity_mismatch_blocked,
        )
        if not decision.approved:
            intent.rejection_reason = decision.rejection_reason
            intent.transition(OrderIntentStage.SIM_REJECTED, decision.rejection_reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent

        reserved_ok, reserve_reason = self.risk_manager.ledger.reserve(
            intent_id=intent.intent_id,
            account_id=profile.account_id,
            canonical_symbol=canonical_symbol.upper(),
            risk_usd=decision.estimated_risk_usd,
        )
        if not reserved_ok:
            intent.rejection_reason = reserve_reason
            intent.transition(OrderIntentStage.SIM_REJECTED, reserve_reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent

        intent.volume = decision.volume
        intent.estimated_risk_usd = decision.estimated_risk_usd
        intent.estimated_swap_cost_usd = decision.estimated_swap_cost_usd
        intent.transition(OrderIntentStage.RISK_APPROVED, f"vol={decision.volume}")

        # Stage 4: DUPLICATE_CHECKED
        dup_ok, dup_reason = self.duplicate_guard.check_and_register(
            idempotency_key=intent.idempotency_key,
            account_id=profile.account_id,
            canonical_symbol=canonical_symbol,
            direction=direction,
            magic_number=profile.magic_number,
        )
        if not dup_ok:
            self.risk_manager.ledger.release_reservation(intent.intent_id, dup_reason)
            intent.rejection_reason = dup_reason
            intent.transition(OrderIntentStage.SIM_REJECTED, dup_reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent
        intent.transition(OrderIntentStage.DUPLICATE_CHECKED)

        # Stage 5: FIREWALL_CHECKED
        self._assert_locks()
        intent.transition(OrderIntentStage.FIREWALL_CHECKED, "SHADOW_ONLY=True")

        # Stage 6: SHADOW_ROUTED
        assert tick is not None
        req_price = tick.ask if direction.upper() == "BUY" else tick.bid
        intent.requested_price = req_price
        intent.transition(OrderIntentStage.SHADOW_ROUTED)

        # Stage 7: SIM_SENT
        if simulate_cancel or (not adapter.is_connected()):
            reason = "INTENT_CANCELLED" if simulate_cancel else "ADAPTER_DISCONNECTED"
            self.risk_manager.ledger.release_reservation(intent.intent_id, reason)
            intent.rejection_reason = reason
            intent.transition(OrderIntentStage.CANCELLED, reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent
        intent.transition(OrderIntentStage.SIM_SENT)

        # Stage 8: SIM_ACKED
        intent.transition(OrderIntentStage.SIM_ACKED)

        # Stage 9/10/11: SIM_REJECTED / SIM_PARTIAL_FILL / SIM_FILLED
        if simulate_rejection_reason:
            self.risk_manager.ledger.release_reservation(intent.intent_id, simulate_rejection_reason)
            intent.rejection_reason = simulate_rejection_reason
            intent.transition(OrderIntentStage.SIM_REJECTED, simulate_rejection_reason)
            self.audit_logger.log_intent(intent)
            intent.transition(OrderIntentStage.AUDIT_LOGGED)
            return intent

        intent.slippage_price = abs(float(simulate_slippage_price))
        if direction.upper() == "BUY":
            intent.fill_price = req_price + intent.slippage_price
        else:
            intent.fill_price = req_price - intent.slippage_price

        ratio = max(0.0, min(1.0, float(simulate_partial_fill_ratio)))
        if ratio < 1.0:
            intent.filled_volume = round(intent.volume * ratio, 8)
            intent.transition(OrderIntentStage.SIM_PARTIAL_FILL, f"ratio={ratio}")
        else:
            intent.filled_volume = intent.volume
            intent.transition(OrderIntentStage.SIM_FILLED, f"fill={intent.fill_price}")

        self.risk_manager.ledger.commit_fill(intent.intent_id, ratio)

        # Stage 12-14: RECONCILED -> AUDIT_LOGGED -> CLOSED
        intent.transition(OrderIntentStage.RECONCILED)
        self.audit_logger.log_intent(intent)
        intent.transition(OrderIntentStage.AUDIT_LOGGED)
        intent.transition(OrderIntentStage.CLOSED)
        return intent

    def record_partial_exit(self, intent_id: str, exit_fraction_of_remaining: float) -> float:
        return self.risk_manager.ledger.record_partial_exit(intent_id, exit_fraction_of_remaining)

    def record_exit(self, intent_id: str, reason: str = "closed") -> float:
        return self.risk_manager.ledger.record_exit(intent_id, reason)

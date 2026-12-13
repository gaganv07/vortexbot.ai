"""
vortex2/multi_account/portfolio_risk.py — Centralized Portfolio Risk Ledger & Swap Model

Enforces strict VORTEX risk & qualification invariants across Octa and Vantage
independently and in aggregate:
- INITIAL_CAPITAL_USD = 200.00 (preserved configured reference capital)
- MAX_RISK_PER_TRADE_USD = 1.00 (including spread, commission, slippage, and swap cost)
- MAX_AGGREGATE_OPEN_RISK_USD = 4.00 (combined across all accounts)
- NO_UPWARD_VOLUME_ROUNDING = True (reject if min lot exceeds $1.00 risk)
- Atomic, concurrency-safe PortfolioRiskLedger (reserve -> commit/partial -> exit -> restart reconcile)
- Broker-specific swap/financing cost calculation (long/short, triple-swap rollover, currency rate)
- LIVE_STRATEGY_QUALIFICATION_STATUS = "NO_ROBUST_EDGE_FOUND_0_OF_7"
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from vortex2.multi_account.broker_adapter import (
    BrokerAccountSnapshot,
    BrokerSymbolSpec,
    BrokerTick,
)

INITIAL_CAPITAL_USD: float = 200.00
OCTA_REFERENCE_BALANCE_USD: float = 205.00
VANTAGE_REFERENCE_BALANCE_USD: float = 207.00
COMBINED_REFERENCE_CAPITAL_USD: float = 412.00

MAX_RISK_PER_TRADE_USD: float = 1.00
MAX_AGGREGATE_OPEN_RISK_USD: float = 4.00
NO_UPWARD_VOLUME_ROUNDING: bool = True

LIVE_STRATEGY_QUALIFICATION_STATUS: str = "NO_ROBUST_EDGE_FOUND_0_OF_7"


@dataclass(frozen=True)
class SwapEstimate:
    signed_swap_usd: float
    financing_cost_usd: float
    rollover_nights: int
    is_estimated: bool


def compute_swap_cost_usd(
    *,
    spec: BrokerSymbolSpec,
    direction: str,
    volume: float,
    holding_days: float = 0.0,
    entry_weekday_utc: int = 0,
    account_currency_rate: float = 1.0,
) -> SwapEstimate:
    """
    Compute broker-specific financing/swap cost in account currency (USD).

    - Negative swap points represent a financing cost (`financing_cost_usd > 0`).
    - Positive swap points represent a favorable credit (`financing_cost_usd = 0.0` so
      credits never inflate stop-loss risk capacity).
    - Handles triple-swap rollover days (`swap_rollover3days`, default Wednesday=3).
    """
    if holding_days <= 0.0 or volume <= 0.0:
        return SwapEstimate(
            signed_swap_usd=0.0,
            financing_cost_usd=0.0,
            rollover_nights=0,
            is_estimated=bool(getattr(spec, "swap_is_estimated", False)),
        )

    dir_u = direction.strip().upper()
    raw_swap = spec.swap_long_points if dir_u == "BUY" else spec.swap_short_points
    if raw_swap is None or not math.isfinite(raw_swap):
        raise ValueError("MISSING_SWAP_SPEC_BLOCKED")
    if not math.isfinite(account_currency_rate) or account_currency_rate <= 0.0:
        raise ValueError("INVALID_CURRENCY_CONVERSION_RATE")

    whole_days = int(math.floor(holding_days))
    triple_day = int(getattr(spec, "swap_rollover3days", 3))
    nights = 0
    for offset in range(whole_days):
        day_of_week = (entry_weekday_utc + offset) % 7
        nights += 3 if day_of_week == triple_day else 1

    if nights == 0 and holding_days > 0.0:
        nights = 1

    point = 10.0 ** (-int(spec.digits)) if spec.digits > 0 else spec.tick_size
    point_value_usd_per_lot = spec.tick_value * (point / spec.tick_size) * account_currency_rate
    signed_usd = float(raw_swap) * point_value_usd_per_lot * float(volume) * float(nights)
    financing_cost = max(0.0, -signed_usd)
    return SwapEstimate(
        signed_swap_usd=round(signed_usd, 6),
        financing_cost_usd=round(financing_cost, 6),
        rollover_nights=nights,
        is_estimated=bool(getattr(spec, "swap_is_estimated", False)),
    )


@dataclass(frozen=True)
class LedgerEvent:
    timestamp_utc: str
    event_type: str
    intent_id: str
    account_id: str
    amount_usd: float
    total_reserved_usd: float
    total_open_usd: float
    note: str = ""


@dataclass
class RiskReservation:
    intent_id: str
    account_id: str
    canonical_symbol: str
    reserved_usd: float
    created_at_utc: str


@dataclass
class OpenRiskPosition:
    intent_id: str
    account_id: str
    canonical_symbol: str
    open_risk_usd: float
    initial_risk_usd: float
    remaining_ratio: float = 1.0


class PortfolioRiskLedger:
    """
    Thread-safe, atomic portfolio risk ledger enforcing the combined $4.00 cap
    across all accounts (Octa + Vantage).
    """

    def __init__(self, max_aggregate_open_risk_usd: float = MAX_AGGREGATE_OPEN_RISK_USD) -> None:
        self.max_aggregate_open_risk_usd = float(max_aggregate_open_risk_usd)
        self._lock = threading.RLock()
        self._reservations: Dict[str, RiskReservation] = {}
        self._open_positions: Dict[str, OpenRiskPosition] = {}
        self._seen_intent_ids: Set[str] = set()
        self._events: List[LedgerEvent] = []

    def _record_event(
        self, event_type: str, intent_id: str, account_id: str, amount_usd: float, note: str = ""
    ) -> None:
        self._events.append(
            LedgerEvent(
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
                event_type=event_type,
                intent_id=intent_id,
                account_id=account_id,
                amount_usd=round(amount_usd, 6),
                total_reserved_usd=round(self.total_reserved_usd(), 6),
                total_open_usd=round(self.total_open_risk_usd(), 6),
                note=note,
            )
        )

    def total_reserved_usd(self) -> float:
        with self._lock:
            return round(sum(r.reserved_usd for r in self._reservations.values()), 6)

    def total_open_risk_usd(self) -> float:
        with self._lock:
            return round(sum(p.open_risk_usd for p in self._open_positions.values()), 6)

    def total_committed_usd(self) -> float:
        with self._lock:
            return round(self.total_reserved_usd() + self.total_open_risk_usd(), 6)

    def open_risk_for_account(self, account_id: str) -> float:
        with self._lock:
            return round(
                sum(
                    p.open_risk_usd
                    for p in self._open_positions.values()
                    if p.account_id == account_id
                ),
                6,
            )

    def reserve(
        self,
        *,
        intent_id: str,
        account_id: str,
        canonical_symbol: str,
        risk_usd: float,
    ) -> Tuple[bool, str]:
        if not intent_id:
            return False, "INVALID_INTENT_ID"
        if not math.isfinite(risk_usd) or risk_usd < 0.0:
            return False, "INVALID_NEGATIVE_RISK"

        with self._lock:
            if intent_id in self._seen_intent_ids:
                return False, f"DUPLICATE_INTENT_ID:{intent_id}"

            projected = self.total_committed_usd() + float(risk_usd)
            if projected > self.max_aggregate_open_risk_usd + 1e-9:
                self._record_event(
                    "RESERVE_REJECTED",
                    intent_id,
                    account_id,
                    risk_usd,
                    f"projected={projected:.4f}>cap={self.max_aggregate_open_risk_usd:.4f}",
                )
                return False, "AGGREGATE_PORTFOLIO_RISK_EXCEEDED"

            self._seen_intent_ids.add(intent_id)
            self._reservations[intent_id] = RiskReservation(
                intent_id=intent_id,
                account_id=account_id,
                canonical_symbol=canonical_symbol,
                reserved_usd=round(float(risk_usd), 6),
                created_at_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._record_event("RESERVED", intent_id, account_id, risk_usd)
            return True, "OK"

    def commit_fill(self, intent_id: str, filled_ratio: float = 1.0) -> float:
        ratio = max(0.0, min(1.0, float(filled_ratio)))
        with self._lock:
            res = self._reservations.pop(intent_id, None)
            if res is None:
                return 0.0
            actual_open = round(res.reserved_usd * ratio, 6)
            if actual_open > 0.0:
                self._open_positions[intent_id] = OpenRiskPosition(
                    intent_id=intent_id,
                    account_id=res.account_id,
                    canonical_symbol=res.canonical_symbol,
                    open_risk_usd=actual_open,
                    initial_risk_usd=res.reserved_usd,
                    remaining_ratio=ratio,
                )
            self._record_event(
                "COMMIT_FILL",
                intent_id,
                res.account_id,
                actual_open,
                f"filled_ratio={ratio}",
            )
            return actual_open

    def release_reservation(self, intent_id: str, reason: str = "") -> float:
        with self._lock:
            res = self._reservations.pop(intent_id, None)
            if res is None:
                return 0.0
            self._record_event("RELEASE_RESERVATION", intent_id, res.account_id, res.reserved_usd, reason)
            return res.reserved_usd

    def record_partial_exit(self, intent_id: str, exit_fraction_of_remaining: float) -> float:
        frac = max(0.0, min(1.0, float(exit_fraction_of_remaining)))
        with self._lock:
            pos = self._open_positions.get(intent_id)
            if pos is None:
                return 0.0
            released = round(pos.open_risk_usd * frac, 6)
            pos.open_risk_usd = max(0.0, round(pos.open_risk_usd - released, 6))
            pos.remaining_ratio = max(0.0, round(pos.remaining_ratio * (1.0 - frac), 6))
            if pos.open_risk_usd <= 1e-9:
                self._open_positions.pop(intent_id, None)
            self._record_event("PARTIAL_EXIT", intent_id, pos.account_id, released)
            return released

    def record_exit(self, intent_id: str, reason: str = "") -> float:
        with self._lock:
            pos = self._open_positions.pop(intent_id, None)
            if pos is None:
                return 0.0
            self._record_event("FULL_EXIT", intent_id, pos.account_id, pos.open_risk_usd, reason)
            return pos.open_risk_usd

    def events(self) -> List[LedgerEvent]:
        with self._lock:
            return list(self._events)

    def export_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "max_aggregate_open_risk_usd": self.max_aggregate_open_risk_usd,
                "open_positions": [
                    {
                        "intent_id": p.intent_id,
                        "account_id": p.account_id,
                        "canonical_symbol": p.canonical_symbol,
                        "open_risk_usd": p.open_risk_usd,
                        "initial_risk_usd": p.initial_risk_usd,
                        "remaining_ratio": p.remaining_ratio,
                    }
                    for p in self._open_positions.values()
                ],
                "reservations": [
                    {
                        "intent_id": r.intent_id,
                        "account_id": r.account_id,
                        "canonical_symbol": r.canonical_symbol,
                        "reserved_usd": r.reserved_usd,
                        "created_at_utc": r.created_at_utc,
                    }
                    for r in self._reservations.values()
                ],
            }

    def reconcile_on_restart(
        self,
        saved_state: Dict[str, Any],
        active_intent_ids: Optional[Set[str]] = None,
    ) -> None:
        """
        Restore open positions from checkpoint, release un-filled stale reservations,
        and drop positions no longer active if `active_intent_ids` is provided.
        """
        with self._lock:
            self._reservations.clear()
            self._open_positions.clear()
            for item in saved_state.get("open_positions", []):
                iid = str(item["intent_id"])
                if active_intent_ids is not None and iid not in active_intent_ids:
                    continue
                risk_val = max(0.0, float(item["open_risk_usd"]))
                if risk_val <= 0.0:
                    continue
                self._seen_intent_ids.add(iid)
                self._open_positions[iid] = OpenRiskPosition(
                    intent_id=iid,
                    account_id=str(item["account_id"]),
                    canonical_symbol=str(item["canonical_symbol"]),
                    open_risk_usd=risk_val,
                    initial_risk_usd=max(risk_val, float(item.get("initial_risk_usd", risk_val))),
                    remaining_ratio=max(0.0, min(1.0, float(item.get("remaining_ratio", 1.0)))),
                )
            self._record_event(
                "RESTART_RECONCILE",
                "system",
                "all",
                self.total_open_risk_usd(),
                f"restored={len(self._open_positions)}",
            )


@dataclass(frozen=True)
class PortfolioRiskDecision:
    approved: bool
    account_id: str
    canonical_symbol: str
    volume: float
    estimated_risk_usd: float
    estimated_cost_usd: float
    estimated_swap_cost_usd: float
    swap_is_estimated: bool
    aggregate_open_risk_after_usd: float
    rejection_reason: str = ""


class MultiAccountPortfolioRiskManager:
    """
    Coordinates per-account and combined portfolio risk across Octa and Vantage
    backed by an atomic PortfolioRiskLedger.
    """

    def __init__(
        self,
        max_risk_per_trade_usd: float = MAX_RISK_PER_TRADE_USD,
        max_aggregate_open_risk_usd: float = MAX_AGGREGATE_OPEN_RISK_USD,
        max_quote_age_sec: float = 15.0,
        max_spread_to_stop_ratio: float = 0.50,
        ledger: Optional[PortfolioRiskLedger] = None,
    ) -> None:
        self.max_risk_per_trade_usd = float(max_risk_per_trade_usd)
        self.max_aggregate_open_risk_usd = float(max_aggregate_open_risk_usd)
        self.max_quote_age_sec = float(max_quote_age_sec)
        self.max_spread_to_stop_ratio = float(max_spread_to_stop_ratio)
        self.ledger = ledger or PortfolioRiskLedger(max_aggregate_open_risk_usd)
        self._account_balances: Dict[str, float] = {}

    def update_account_balance(self, account_id: str, balance_usd: float) -> None:
        self._account_balances[account_id] = float(balance_usd)

    def set_open_risk(self, account_id: str, open_risk_usd: float) -> None:
        """Legacy helper for unit tests; delegates to ledger synthetic open entry."""
        synth_id = f"manual_open_{account_id}"
        self.ledger.record_exit(synth_id, "replace_manual")
        val = max(0.0, float(open_risk_usd))
        if val > 0.0:
            ok, _ = self.ledger.reserve(
                intent_id=f"{synth_id}_{len(self.ledger.events())}",
                account_id=account_id,
                canonical_symbol="MANUAL",
                risk_usd=val,
            )
            if ok:
                last_id = self.ledger.events()[-1].intent_id
                self.ledger.commit_fill(last_id, 1.0)

    def total_combined_balance_usd(self) -> float:
        return sum(self._account_balances.values())

    def total_aggregate_open_risk_usd(self) -> float:
        return self.ledger.total_open_risk_usd()

    def total_committed_risk_usd(self) -> float:
        return self.ledger.total_committed_usd()

    def evaluate_trade(
        self,
        *,
        account_id: str,
        snapshot: Optional[BrokerAccountSnapshot],
        spec: Optional[BrokerSymbolSpec],
        tick: Optional[BrokerTick],
        stop_distance_price: float,
        direction: str = "BUY",
        holding_days: float = 0.0,
        entry_weekday_utc: int = 0,
        account_currency_rate: float = 1.0,
        require_swap_spec: bool = False,
        estimated_slippage_usd_per_lot: float = 0.0,
        equity_mismatch_blocked: bool = False,
        now_utc: Optional[datetime] = None,
    ) -> PortfolioRiskDecision:
        sym = spec.canonical_symbol if spec else (tick.canonical_symbol if tick else "UNKNOWN")

        def _reject(reason: str, est_risk: float = 0.0, est_cost: float = 0.0, est_swap: float = 0.0) -> PortfolioRiskDecision:
            return PortfolioRiskDecision(
                approved=False,
                account_id=account_id,
                canonical_symbol=sym,
                volume=0.0,
                estimated_risk_usd=est_risk,
                estimated_cost_usd=est_cost,
                estimated_swap_cost_usd=est_swap,
                swap_is_estimated=bool(getattr(spec, "swap_is_estimated", False)) if spec else False,
                aggregate_open_risk_after_usd=self.total_committed_risk_usd(),
                rejection_reason=reason,
            )

        if equity_mismatch_blocked:
            return _reject("EQUITY_MISMATCH_BLOCKED")
        if snapshot is None or snapshot.equity <= 0.0:
            return _reject("ACCOUNT_SNAPSHOT_INVALID")
        if spec is None or not spec.is_valid():
            return _reject("INVALID_SPEC_BLOCKED")
        if tick is None or not tick.is_valid():
            return _reject("INVALID_QUOTE_BLOCKED")

        now = now_utc or datetime.now(timezone.utc)
        if tick.age_seconds(now) > self.max_quote_age_sec:
            return _reject("STALE_DATA_BLOCKED")
        if not math.isfinite(stop_distance_price) or stop_distance_price <= 0.0:
            return _reject("INVALID_STOP_DISTANCE")
        if tick.spread / stop_distance_price > self.max_spread_to_stop_ratio:
            return _reject("SPREAD_SPIKE_BLOCKED")

        if require_swap_spec and (
            spec.swap_long_points is None
            or spec.swap_short_points is None
            or not math.isfinite(spec.swap_long_points)
            or not math.isfinite(spec.swap_short_points)
        ):
            return _reject("MISSING_SWAP_SPEC_BLOCKED")

        try:
            swap_1lot = compute_swap_cost_usd(
                spec=spec,
                direction=direction,
                volume=1.0,
                holding_days=holding_days,
                entry_weekday_utc=entry_weekday_utc,
                account_currency_rate=account_currency_rate,
            )
        except ValueError as exc:
            return _reject(str(exc))

        usd_per_price_unit_per_lot = spec.tick_value / spec.tick_size
        stop_loss_usd_per_lot = stop_distance_price * usd_per_price_unit_per_lot
        spread_cost_usd_per_lot = tick.spread * usd_per_price_unit_per_lot
        cost_usd_per_lot = (
            spread_cost_usd_per_lot
            + spec.commission_per_lot_usd
            + max(0.0, estimated_slippage_usd_per_lot)
            + swap_1lot.financing_cost_usd
        )
        total_risk_per_lot = stop_loss_usd_per_lot + cost_usd_per_lot

        if total_risk_per_lot <= 0.0 or not math.isfinite(total_risk_per_lot):
            return _reject("INVALID_RISK_CALCULATION")

        raw_vol = self.max_risk_per_trade_usd / total_risk_per_lot
        steps = math.floor(raw_vol / spec.volume_step)
        volume = round(steps * spec.volume_step, 8)
        volume = min(volume, spec.volume_max)

        if volume < spec.volume_min:
            return _reject(
                "MIN_VOLUME_EXCEEDS_RISK_CAP",
                est_risk=round(spec.volume_min * total_risk_per_lot, 4),
                est_cost=round(spec.volume_min * cost_usd_per_lot, 4),
                est_swap=round(spec.volume_min * swap_1lot.financing_cost_usd, 4),
            )

        est_risk = round(volume * total_risk_per_lot, 4)
        est_cost = round(volume * cost_usd_per_lot, 4)
        est_swap = round(volume * swap_1lot.financing_cost_usd, 4)

        if est_risk > self.max_risk_per_trade_usd + 1e-9:
            return _reject("TRADE_RISK_CAP_EXCEEDED", est_risk, est_cost, est_swap)

        required_margin = volume * spec.margin_initial_per_lot_usd
        if required_margin > snapshot.free_margin:
            return _reject("MARGIN_INSUFFICIENT_BLOCKED", est_risk, est_cost, est_swap)

        agg_after = round(self.total_committed_risk_usd() + est_risk, 4)
        if agg_after > self.max_aggregate_open_risk_usd + 1e-9:
            return _reject("AGGREGATE_PORTFOLIO_RISK_EXCEEDED", est_risk, est_cost, est_swap)

        return PortfolioRiskDecision(
            approved=True,
            account_id=account_id,
            canonical_symbol=sym,
            volume=volume,
            estimated_risk_usd=est_risk,
            estimated_cost_usd=est_cost,
            estimated_swap_cost_usd=est_swap,
            swap_is_estimated=swap_1lot.is_estimated,
            aggregate_open_risk_after_usd=agg_after,
            rejection_reason="",
        )

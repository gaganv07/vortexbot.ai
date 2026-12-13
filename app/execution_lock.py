"""
app/execution_lock.py — Hard Backend Execution Lock (Read-Only / Shadow Mode)

Enforces strict non-execution guarantees for live MT5 connectivity:
  HARD_DISARMED = True
  SHADOW_ONLY = True
  ORDER_EXECUTION_ENABLED = False
  LIVE_TRADING_ENABLED = False

Every backend order submission, modification, cancellation, and position
closing path MUST consult this module and fail closed while locked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict

logger = logging.getLogger(__name__)

# Mandatory non-execution constants (immutable runtime lock)
HARD_DISARMED: bool = True
SHADOW_ONLY: bool = True
ORDER_EXECUTION_ENABLED: bool = False
LIVE_TRADING_ENABLED: bool = False


class ExecutionLockError(RuntimeError):
    """Raised or returned when an order execution path is invoked while locked."""


@dataclass(frozen=True)
class ExecutionLockState:
    hard_disarmed: bool = HARD_DISARMED
    shadow_only: bool = SHADOW_ONLY
    order_execution_enabled: bool = ORDER_EXECUTION_ENABLED
    live_trading_enabled: bool = LIVE_TRADING_ENABLED

    @property
    def is_locked(self) -> bool:
        return (
            self.hard_disarmed
            or self.shadow_only
            or not self.order_execution_enabled
            or not self.live_trading_enabled
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "HARD_DISARMED": self.hard_disarmed,
            "SHADOW_ONLY": self.shadow_only,
            "ORDER_EXECUTION_ENABLED": self.order_execution_enabled,
            "LIVE_TRADING_ENABLED": self.live_trading_enabled,
            "execution_locked": self.is_locked,
            "posture": "HARD_DISARMED_READ_ONLY" if self.is_locked else "UNLOCKED",
        }


LOCK_STATE = ExecutionLockState()


def is_execution_locked() -> bool:
    """Return True whenever any execution-lock safety invariant is active."""
    return (
        HARD_DISARMED
        or SHADOW_ONLY
        or (not ORDER_EXECUTION_ENABLED)
        or (not LIVE_TRADING_ENABLED)
        or LOCK_STATE.is_locked
    )


def execution_lock_reason(action: str = "order_execution", symbol: str = "") -> str:
    """Return a structured rejection reason explaining the active execution lock."""
    target = f" on {symbol}" if symbol else ""
    return (
        f"EXECUTION_LOCKED: {action}{target} blocked "
        f"(HARD_DISARMED={HARD_DISARMED}, SHADOW_ONLY={SHADOW_ONLY}, "
        f"ORDER_EXECUTION_ENABLED={ORDER_EXECUTION_ENABLED}, "
        f"LIVE_TRADING_ENABLED={LIVE_TRADING_ENABLED})"
    )


def execution_lock_status() -> Dict[str, Any]:
    """Return a serializable dictionary of the current execution lock posture."""
    return {
        "HARD_DISARMED": HARD_DISARMED,
        "SHADOW_ONLY": SHADOW_ONLY,
        "ORDER_EXECUTION_ENABLED": ORDER_EXECUTION_ENABLED,
        "LIVE_TRADING_ENABLED": LIVE_TRADING_ENABLED,
        "execution_locked": is_execution_locked(),
        "posture": "HARD_DISARMED_READ_ONLY" if is_execution_locked() else "UNLOCKED",
    }


def block_if_locked(action: str = "order_execution", symbol: str = "") -> tuple[bool, str]:
    """Log and return (True, reason) if execution is locked, else (False, '')."""
    if is_execution_locked():
        reason = execution_lock_reason(action=action, symbol=symbol)
        logger.warning(reason)
        return True, reason
    return False, ""

"""
vortex2/multi_account/account_management.py — Multi-Account Registry, Health & Sync

Provides:
- AccountProfile: Credential-safe configuration for Octa / Vantage / generic MT5 accounts.
- MultiAccountRegistry: Loads, validates, and isolates independent accounts.
- AccountHealthMonitor: Tracks heartbeats, reconnects, quote staleness, and margin health.
- AccountStateSynchronizer: Reconciles expected vs broker positions and equity mismatch checks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.multi_account.account_registry import mask_credential
from vortex2.multi_account.broker_adapter import (
    BrokerAccountSnapshot,
    BrokerAdapter,
    BrokerPosition,
    BrokerTick,
)


class AccountHealthStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    DISCONNECTED = "DISCONNECTED"
    STALE_DATA = "STALE_DATA"
    EQUITY_MISMATCH_BLOCKED = "EQUITY_MISMATCH_BLOCKED"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"


@dataclass
class AccountProfile:
    """Isolated configuration for one MT5 broker account."""

    account_id: str
    broker: str  # "octa" | "vantage" | "mock"
    login: int = 0
    server: str = ""
    password_env_var: str = ""
    terminal_path: str = ""
    portable_data_dir: str = ""
    magic_number: int = 20250701
    reference_balance_usd: float = 200.0
    configured_capital_usd: float = 200.0
    max_risk_per_trade_usd: float = 1.0
    max_daily_drawdown_pct: float = 3.0
    enabled: bool = True
    shadow_only: bool = True
    symbols: Tuple[str, ...] = (
        "XAUUSD",
        "EURUSD",
        "GBPUSD",
        "USDJPY",
        "NAS100",
        "US30",
        "BTCUSD",
    )

    def resolve_password(self) -> str:
        if self.password_env_var:
            return os.getenv(self.password_env_var, "").strip()
        return ""

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            "account_id": self.account_id,
            "broker": self.broker,
            "login": self.login,
            "server": self.server,
            "password_masked": mask_credential(self.resolve_password()),
            "password_env_var": self.password_env_var,
            "terminal_path": self.terminal_path,
            "portable_data_dir": self.portable_data_dir,
            "magic_number": self.magic_number,
            "reference_balance_usd": self.reference_balance_usd,
            "configured_capital_usd": self.configured_capital_usd,
            "max_risk_per_trade_usd": self.max_risk_per_trade_usd,
            "max_daily_drawdown_pct": self.max_daily_drawdown_pct,
            "enabled": self.enabled,
            "shadow_only": self.shadow_only,
            "symbols": list(self.symbols),
        }


class MultiAccountRegistry:
    """Validates and stores isolated broker account profiles."""

    def __init__(self) -> None:
        self._profiles: Dict[str, AccountProfile] = {}

    def register(self, profile: AccountProfile) -> None:
        if not profile.account_id:
            raise ValueError("account_id must be non-empty")
        if profile.account_id in self._profiles:
            raise ValueError(f"Duplicate account_id: {profile.account_id}")
        if not profile.shadow_only:
            raise ValueError(
                f"Account '{profile.account_id}' must remain shadow_only=True"
            )
        for existing in self._profiles.values():
            if existing.magic_number == profile.magic_number:
                raise ValueError(
                    f"Duplicate magic_number {profile.magic_number} between "
                    f"{existing.account_id} and {profile.account_id}"
                )
            if (
                existing.portable_data_dir
                and profile.portable_data_dir
                and os.path.normcase(existing.portable_data_dir)
                == os.path.normcase(profile.portable_data_dir)
            ):
                raise ValueError(
                    f"Shared portable_data_dir '{profile.portable_data_dir}' is forbidden"
                )
            if (
                existing.login
                and profile.login
                and existing.login == profile.login
                and existing.server == profile.server
            ):
                raise ValueError(
                    f"Duplicate login/server ({profile.login}@{profile.server})"
                )
        self._profiles[profile.account_id] = profile

    def get(self, account_id: str) -> Optional[AccountProfile]:
        return self._profiles.get(account_id)

    def list_profiles(self, enabled_only: bool = False) -> List[AccountProfile]:
        profiles = list(self._profiles.values())
        if enabled_only:
            return [p for p in profiles if p.enabled]
        return profiles

    @classmethod
    def from_json_file(cls, path: Path) -> "MultiAccountRegistry":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("Accounts JSON must be a list of account objects")
        reg = cls()
        for idx, item in enumerate(raw):
            if "password" in item and str(item.get("password", "")).strip():
                raise ValueError(
                    f"Plaintext password found at index {idx}; use password_env_var instead"
                )
            reg.register(
                AccountProfile(
                    account_id=str(item["account_id"]),
                    broker=str(item.get("broker", "mock")),
                    login=int(item.get("login", 0)),
                    server=str(item.get("server", "")),
                    password_env_var=str(item.get("password_env_var", "")),
                    terminal_path=str(item.get("terminal_path", "")),
                    portable_data_dir=str(
                        item.get("portable_terminal_directory")
                        or item.get("portable_data_dir", "")
                    ),
                    magic_number=int(item.get("magic_number", 20250701 + idx)),
                    reference_balance_usd=float(
                        item.get("reference_balance_usd", item.get("initial_balance", 200.0))
                    ),
                    configured_capital_usd=float(
                        item.get("configured_capital_usd", 200.0)
                    ),
                    max_risk_per_trade_usd=float(
                        item.get("max_risk_per_trade_usd", 1.0)
                    ),
                    max_daily_drawdown_pct=float(
                        item.get("daily_drawdown_limit_pct", 3.0)
                    ),
                    enabled=bool(item.get("enabled", True)),
                    shadow_only=True,
                    symbols=tuple(item.get("symbols") or AccountProfile.symbols),
                )
            )
        return reg

    @classmethod
    def default_octa_vantage_pair(cls) -> "MultiAccountRegistry":
        """Build the standard isolated Octa (~$205) + Vantage (~$207) profile pair."""
        reg = cls()
        reg.register(
            AccountProfile(
                account_id="octa_primary",
                broker="octa",
                login=int(os.getenv("OCTA_MT5_LOGIN", "0") or 0),
                server=os.getenv("OCTA_MT5_SERVER", "OctaFX-Real"),
                password_env_var="OCTA_MT5_PASSWORD",
                terminal_path=os.getenv(
                    "OCTA_MT5_PATH", r"C:\MT5_Terminals\Octa\terminal64.exe"
                ),
                portable_data_dir=os.getenv(
                    "OCTA_DATA_DIR", r"C:\MT5_Terminals\Octa"
                ),
                magic_number=20250701,
                reference_balance_usd=float(
                    os.getenv("OCTA_REFERENCE_BALANCE_USD", "205.0")
                ),
                configured_capital_usd=200.0,
            )
        )
        reg.register(
            AccountProfile(
                account_id="vantage_primary",
                broker="vantage",
                login=int(os.getenv("VANTAGE_MT5_LOGIN", "0") or 0),
                server=os.getenv("VANTAGE_MT5_SERVER", "VantageInternational-Live"),
                password_env_var="VANTAGE_MT5_PASSWORD",
                terminal_path=os.getenv(
                    "VANTAGE_MT5_PATH", r"C:\MT5_Terminals\Vantage\terminal64.exe"
                ),
                portable_data_dir=os.getenv(
                    "VANTAGE_DATA_DIR", r"C:\MT5_Terminals\Vantage"
                ),
                magic_number=20250702,
                reference_balance_usd=float(
                    os.getenv("VANTAGE_REFERENCE_BALANCE_USD", "207.0")
                ),
                configured_capital_usd=200.0,
            )
        )
        return reg


@dataclass
class AccountHealthReport:
    account_id: str
    status: AccountHealthStatus
    connected: bool
    heartbeat_age_sec: float
    reconnect_count: int
    consecutive_failures: int
    last_error: str = ""
    checked_at_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class AccountHealthMonitor:
    """Monitors connectivity, quote freshness, and failure circuit breakers per account."""

    def __init__(
        self,
        max_quote_age_sec: float = 15.0,
        max_consecutive_failures: int = 3,
    ) -> None:
        self.max_quote_age_sec = max_quote_age_sec
        self.max_consecutive_failures = max_consecutive_failures
        self._last_heartbeat: Dict[str, datetime] = {}
        self._reconnect_counts: Dict[str, int] = {}
        self._failures: Dict[str, int] = {}
        self._last_errors: Dict[str, str] = {}

    def record_heartbeat(self, account_id: str, now_utc: Optional[datetime] = None) -> None:
        self._last_heartbeat[account_id] = now_utc or datetime.now(timezone.utc)
        self._failures[account_id] = 0
        self._last_errors[account_id] = ""

    def record_failure(self, account_id: str, error: str) -> None:
        self._failures[account_id] = self._failures.get(account_id, 0) + 1
        self._last_errors[account_id] = error

    def attempt_reconnect(self, adapter: BrokerAdapter) -> bool:
        self._reconnect_counts[adapter.account_id] = (
            self._reconnect_counts.get(adapter.account_id, 0) + 1
        )
        ok = adapter.connect()
        if ok:
            self.record_heartbeat(adapter.account_id)
        else:
            self.record_failure(adapter.account_id, "reconnect_failed")
        return ok

    def check(
        self,
        adapter: BrokerAdapter,
        sample_tick: Optional[BrokerTick] = None,
        now_utc: Optional[datetime] = None,
    ) -> AccountHealthReport:
        now = now_utc or datetime.now(timezone.utc)
        acct = adapter.account_id
        failures = self._failures.get(acct, 0)
        reconnects = self._reconnect_counts.get(acct, 0)
        last_hb = self._last_heartbeat.get(acct)
        hb_age = (now - last_hb).total_seconds() if last_hb else float("inf")

        if failures >= self.max_consecutive_failures:
            return AccountHealthReport(
                account_id=acct,
                status=AccountHealthStatus.CIRCUIT_OPEN,
                connected=adapter.is_connected(),
                heartbeat_age_sec=hb_age,
                reconnect_count=reconnects,
                consecutive_failures=failures,
                last_error=self._last_errors.get(acct, "circuit_open"),
                checked_at_utc=now,
            )

        if not adapter.is_connected():
            return AccountHealthReport(
                account_id=acct,
                status=AccountHealthStatus.DISCONNECTED,
                connected=False,
                heartbeat_age_sec=hb_age,
                reconnect_count=reconnects,
                consecutive_failures=failures,
                last_error=self._last_errors.get(acct, "disconnected"),
                checked_at_utc=now,
            )

        if sample_tick is not None and sample_tick.age_seconds(now) > self.max_quote_age_sec:
            return AccountHealthReport(
                account_id=acct,
                status=AccountHealthStatus.STALE_DATA,
                connected=True,
                heartbeat_age_sec=hb_age,
                reconnect_count=reconnects,
                consecutive_failures=failures,
                last_error=f"stale_quote_age={sample_tick.age_seconds(now):.2f}s",
                checked_at_utc=now,
            )

        self.record_heartbeat(acct, now)
        return AccountHealthReport(
            account_id=acct,
            status=AccountHealthStatus.HEALTHY,
            connected=True,
            heartbeat_age_sec=0.0,
            reconnect_count=reconnects,
            consecutive_failures=0,
            checked_at_utc=now,
        )


@dataclass(frozen=True)
class ReconciliationResult:
    account_id: str
    in_sync: bool
    equity_mismatch_blocked: bool
    expected_tickets: Tuple[int, ...]
    observed_tickets: Tuple[int, ...]
    orphan_tickets: Tuple[int, ...]
    missing_tickets: Tuple[int, ...]
    snapshot_equity_usd: float
    configured_capital_usd: float
    reason: str = ""


class AccountStateSynchronizer:
    """Reconciles local expected positions and equity invariants against broker snapshots."""

    def __init__(self, equity_mismatch_tolerance_pct: float = 15.0) -> None:
        self.equity_mismatch_tolerance_pct = equity_mismatch_tolerance_pct

    def reconcile(
        self,
        profile: AccountProfile,
        adapter: BrokerAdapter,
        expected_tickets: Tuple[int, ...] = (),
    ) -> ReconciliationResult:
        snap: Optional[BrokerAccountSnapshot] = adapter.get_account_snapshot()
        if snap is None:
            return ReconciliationResult(
                account_id=profile.account_id,
                in_sync=False,
                equity_mismatch_blocked=True,
                expected_tickets=expected_tickets,
                observed_tickets=(),
                orphan_tickets=(),
                missing_tickets=expected_tickets,
                snapshot_equity_usd=0.0,
                configured_capital_usd=profile.configured_capital_usd,
                reason="ACCOUNT_SNAPSHOT_UNAVAILABLE",
            )

        positions: List[BrokerPosition] = adapter.get_open_positions(
            magic_number=profile.magic_number
        )
        observed = tuple(sorted(p.ticket for p in positions))
        exp_set = set(expected_tickets)
        obs_set = set(observed)
        orphans = tuple(sorted(obs_set - exp_set))
        missing = tuple(sorted(exp_set - obs_set))

        ref = max(profile.reference_balance_usd, 1e-9)
        drift_pct = abs(snap.equity - ref) / ref * 100.0
        eq_blocked = drift_pct > self.equity_mismatch_tolerance_pct

        reasons: List[str] = []
        if eq_blocked:
            reasons.append(
                f"EQUITY_MISMATCH_BLOCKED(equity={snap.equity:.2f},ref={ref:.2f},drift={drift_pct:.2f}%)"
            )
        if orphans:
            reasons.append(f"ORPHAN_POSITIONS={orphans}")
        if missing:
            reasons.append(f"MISSING_POSITIONS={missing}")

        in_sync = (not eq_blocked) and (not orphans) and (not missing)
        return ReconciliationResult(
            account_id=profile.account_id,
            in_sync=in_sync,
            equity_mismatch_blocked=eq_blocked,
            expected_tickets=tuple(sorted(expected_tickets)),
            observed_tickets=observed,
            orphan_tickets=orphans,
            missing_tickets=missing,
            snapshot_equity_usd=snap.equity,
            configured_capital_usd=profile.configured_capital_usd,
            reason="; ".join(reasons) if reasons else "IN_SYNC",
        )

"""
vortex2/multi_account/broker_adapter.py — Broker-Independent Adapter Layer

Provides:
- BrokerAdapter (ABC): Standard read-only & shadow contract.
- MT5ReadOnlyAdapter: Genuine MetaTrader5 read-only terminal connectivity with
  strict identity verification (login, server, company), isolated terminal paths,
  dynamic account/spec/tick/position queries, and fail-closed safety.
- OctaAdapter / VantageAdapter: Real MT5 read-only adapters (`is_mock=False`).
- MockBrokerAdapter / MockOctaAdapter / MockVantageAdapter: Explicit test mocks (`is_mock=True`).

All adapters enforce VORTEX execution locks (HARD_DISARMED=True,
SHADOW_ONLY=True, ORDER_EXECUTION_ENABLED=False, LIVE_TRADING_ENABLED=False,
STAGE2_PERMANENTLY_DISARMED=True) and never submit real broker orders.
"""

from __future__ import annotations

import logging
import math
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from app.execution_lock import (
    ExecutionLockError,
    HARD_DISARMED,
    LIVE_TRADING_ENABLED,
    ORDER_EXECUTION_ENABLED,
    SHADOW_ONLY,
    block_if_locked,
)
from app.multi_account.account_registry import mask_credential
from vortex2.security.execution_firewall import STAGE2_PERMANENTLY_DISARMED

logger = logging.getLogger(__name__)

try:
    import MetaTrader5 as _mt5_lib
except ImportError:
    _mt5_lib = None

CANONICAL_SYMBOLS: tuple[str, ...] = (
    "XAUUSD",
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "NAS100",
    "US30",
    "BTCUSD",
)


@dataclass(frozen=True)
class BrokerSymbolSpec:
    """Normalized broker contract specification for a single symbol."""

    canonical_symbol: str
    broker_symbol: str
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    tick_size: float
    tick_value: float
    digits: int
    spread_points: float = 0.0
    stop_level_points: float = 0.0
    freeze_level_points: float = 0.0
    commission_per_lot_usd: float = 0.0
    swap_long_points: Optional[float] = 0.0
    swap_short_points: Optional[float] = 0.0
    swap_rollover3days: int = 3
    swap_is_estimated: bool = False
    margin_initial_per_lot_usd: float = 0.0

    def is_valid(self) -> bool:
        values = (
            self.contract_size,
            self.volume_min,
            self.volume_max,
            self.volume_step,
            self.tick_size,
            self.tick_value,
        )
        return (
            bool(self.canonical_symbol)
            and bool(self.broker_symbol)
            and all(math.isfinite(v) and v > 0.0 for v in values)
            and self.volume_max >= self.volume_min
            and self.digits >= 0
        )


@dataclass(frozen=True)
class BrokerTick:
    """Normalized bid/ask quote snapshot with UTC timestamp."""

    canonical_symbol: str
    broker_symbol: str
    bid: float
    ask: float
    timestamp_utc: datetime
    volume: float = 0.0

    @property
    def spread(self) -> float:
        return max(0.0, self.ask - self.bid)

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)

    def age_seconds(self, now_utc: Optional[datetime] = None) -> float:
        ref = now_utc or datetime.now(timezone.utc)
        ts = self.timestamp_utc
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return max(0.0, (ref - ts).total_seconds())

    def is_valid(self) -> bool:
        return (
            math.isfinite(self.bid)
            and math.isfinite(self.ask)
            and self.bid > 0.0
            and self.ask >= self.bid
        )


@dataclass(frozen=True)
class BrokerAccountSnapshot:
    """Point-in-time read-only account state reported by a broker."""

    account_id: str
    broker_name: str
    login: int
    server: str
    currency: str
    balance: float
    equity: float
    margin: float
    free_margin: float
    margin_level_pct: float
    leverage: int
    trade_allowed: bool
    company: str = ""
    is_mock: bool = False
    timestamp_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class BrokerPosition:
    """Read-only position snapshot."""

    ticket: int
    account_id: str
    canonical_symbol: str
    broker_symbol: str
    direction: str  # "BUY" | "SELL"
    volume: float
    open_price: float
    stop_loss: float
    take_profit: float
    unrealized_pnl_usd: float
    magic_number: int
    comment: str = ""
    opened_at_utc: Optional[datetime] = None


class BrokerAdapter(ABC):
    """Abstract broker-independent interface for read-only observation & shadow simulation."""

    broker_name: str = "generic"
    is_mock: bool = False

    def __init__(
        self,
        account_id: str,
        login: int = 0,
        server: str = "",
        symbol_aliases: Optional[Dict[str, Sequence[str]]] = None,
    ) -> None:
        self.account_id = account_id
        self.login = login
        self.server = server
        self.symbol_aliases: Dict[str, tuple[str, ...]] = {
            k: tuple(v) for k, v in (symbol_aliases or {}).items()
        }
        self._resolved_symbols: Dict[str, str] = {}
        self._connected: bool = False

    def map_symbol(self, canonical_symbol: str, available_symbols: Optional[Sequence[str]] = None) -> str:
        """Resolve canonical VORTEX symbol to broker-specific symbol name."""
        key = canonical_symbol.upper()
        if key in self._resolved_symbols:
            return self._resolved_symbols[key]

        candidates = self.symbol_aliases.get(key, (key,))
        if available_symbols is not None:
            avail_set = set(available_symbols)
            for cand in candidates:
                if cand in avail_set:
                    self._resolved_symbols[key] = cand
                    return cand
        resolved = candidates[0]
        self._resolved_symbols[key] = resolved
        return resolved

    def unmap_symbol(self, broker_symbol: str) -> str:
        """Reverse-map a broker symbol back to its canonical VORTEX symbol."""
        for canonical, resolved in self._resolved_symbols.items():
            if resolved == broker_symbol:
                return canonical
        for canonical, candidates in self.symbol_aliases.items():
            if broker_symbol in candidates:
                return canonical
        return broker_symbol.upper()

    @staticmethod
    def verify_shadow_locks() -> None:
        """Assert that all five execution locks remain permanently active."""
        if not (
            HARD_DISARMED
            and SHADOW_ONLY
            and (not ORDER_EXECUTION_ENABLED)
            and (not LIVE_TRADING_ENABLED)
            and STAGE2_PERMANENTLY_DISARMED
        ):
            raise RuntimeError("Execution lock invariant violated; refusing broker operation")

    @abstractmethod
    def connect(self) -> bool:
        """Establish read-only connection."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close connection cleanly."""

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if adapter session is healthy."""

    @abstractmethod
    def get_account_snapshot(self) -> Optional[BrokerAccountSnapshot]:
        """Return current read-only account snapshot."""

    @abstractmethod
    def get_symbol_spec(self, canonical_symbol: str) -> Optional[BrokerSymbolSpec]:
        """Return normalized symbol specification."""

    @abstractmethod
    def get_tick(self, canonical_symbol: str) -> Optional[BrokerTick]:
        """Return latest bid/ask tick."""

    @abstractmethod
    def get_open_positions(self, magic_number: Optional[int] = None) -> List[BrokerPosition]:
        """Return currently open positions."""

    def send_live_order(self, *args: Any, **kwargs: Any) -> None:
        """Hard-blocked live execution guard; always raises ExecutionLockError."""
        self.verify_shadow_locks()
        action = f"{self.broker_name}.send_live_order({self.account_id})"
        block_if_locked(action)
        raise ExecutionLockError(f"Live execution permanently blocked: {action}")


class MT5ReadOnlyAdapter(BrokerAdapter):
    """
    Genuine MetaTrader5 read-only broker adapter.

    Fail-closed design:
    - Never fabricates balances, quotes, specifications, or connection state.
    - Rejects shared terminal_path / portable_data_dir across active adapters.
    - Verifies login, server, and company identity after terminal connection.
    - Never logs passwords or unmasked account numbers.
    """

    is_mock: bool = False
    _TERMINAL_LOCK = threading.Lock()
    _ACTIVE_TERMINALS: Dict[str, str] = {}

    def __init__(
        self,
        *,
        account_id: str,
        broker_name: str,
        login: int,
        server: str,
        company_substring: str = "",
        password_env_var: str = "",
        terminal_path: str = "",
        portable_data_dir: str = "",
        symbol_aliases: Optional[Dict[str, Sequence[str]]] = None,
        mt5_module: Optional[Any] = None,
    ) -> None:
        super().__init__(
            account_id=account_id,
            login=int(login),
            server=server,
            symbol_aliases=symbol_aliases,
        )
        self.broker_name = broker_name
        self.company_substring = company_substring
        self.password_env_var = password_env_var
        self.terminal_path = terminal_path
        self.portable_data_dir = portable_data_dir
        self._mt5 = mt5_module if mt5_module is not None else _mt5_lib
        self._using_injected_mt5 = mt5_module is not None
        self._last_error: str = ""
        self._available_symbols_cache: Optional[List[str]] = None

    @property
    def last_error(self) -> str:
        return self._last_error

    def _terminal_key(self) -> str:
        raw = self.portable_data_dir or self.terminal_path or ""
        return os.path.normcase(os.path.abspath(raw)) if raw else ""

    def _acquire_terminal_slot(self) -> bool:
        key = self._terminal_key()
        if not key:
            return True
        with self._TERMINAL_LOCK:
            owner = self._ACTIVE_TERMINALS.get(key)
            if owner is not None and owner != self.account_id:
                self._last_error = f"SHARED_TERMINAL_PATH_FORBIDDEN:{owner}"
                return False
            self._ACTIVE_TERMINALS[key] = self.account_id
            return True

    def _release_terminal_slot(self) -> None:
        key = self._terminal_key()
        if not key:
            return
        with self._TERMINAL_LOCK:
            if self._ACTIVE_TERMINALS.get(key) == self.account_id:
                self._ACTIVE_TERMINALS.pop(key, None)

    def connect(self) -> bool:
        self.verify_shadow_locks()
        self._connected = False
        self._last_error = ""

        if self._mt5 is None:
            self._last_error = "MT5_PACKAGE_UNAVAILABLE"
            return False

        if not self.terminal_path:
            self._last_error = "TERMINAL_PATH_REQUIRED"
            return False

        if (not self._using_injected_mt5) and (not os.path.exists(self.terminal_path)):
            self._last_error = f"TERMINAL_NOT_FOUND:{self.terminal_path}"
            return False

        if not self._acquire_terminal_slot():
            return False

        try:
            try:
                init_ok = self._mt5.initialize(path=self.terminal_path, portable=True)
            except TypeError:
                init_ok = self._mt5.initialize(path=self.terminal_path)

            if not init_ok:
                self._last_error = f"MT5_INIT_FAILED:{self._mt5.last_error()}"
                self._release_terminal_slot()
                return False

            password = os.getenv(self.password_env_var, "").strip() if self.password_env_var else ""
            if self.login > 0 and password:
                login_ok = self._mt5.login(
                    login=self.login,
                    password=password,
                    server=self.server,
                )
                if not login_ok:
                    self._last_error = f"MT5_LOGIN_FAILED:{self._mt5.last_error()}"
                    self._safe_shutdown()
                    return False

            info = self._mt5.account_info()
            if info is None:
                self._last_error = "MT5_ACCOUNT_INFO_UNAVAILABLE"
                self._safe_shutdown()
                return False

            actual_login = int(getattr(info, "login", 0) or 0)
            actual_server = str(getattr(info, "server", "") or "")
            actual_company = str(getattr(info, "company", "") or "")

            if self.login > 0 and actual_login != self.login:
                self._last_error = (
                    f"ACCOUNT_IDENTITY_MISMATCH:expected={mask_credential(self.login)},"
                    f"actual={mask_credential(actual_login)}"
                )
                self._safe_shutdown()
                return False

            if self.server and actual_server.lower() != self.server.lower():
                self._last_error = (
                    f"BROKER_SERVER_MISMATCH:expected={self.server},actual={actual_server}"
                )
                self._safe_shutdown()
                return False

            if (
                self.company_substring
                and actual_company
                and self.company_substring.lower() not in actual_company.lower()
            ):
                self._last_error = (
                    f"BROKER_COMPANY_MISMATCH:expected={self.company_substring},actual={actual_company}"
                )
                self._safe_shutdown()
                return False

            self._connected = True
            return True
        except Exception as exc:
            self._last_error = f"MT5_CONNECT_EXCEPTION:{type(exc).__name__}"
            self._safe_shutdown()
            return False

    def _safe_shutdown(self) -> None:
        try:
            if self._mt5 is not None:
                self._mt5.shutdown()
        except Exception:
            pass
        self._connected = False
        self._release_terminal_slot()

    def disconnect(self) -> None:
        self._safe_shutdown()

    def is_connected(self) -> bool:
        if not self._connected or self._mt5 is None:
            return False
        try:
            return self._mt5.terminal_info() is not None and self._mt5.account_info() is not None
        except Exception:
            return False

    def get_available_symbols(self) -> List[str]:
        if not self.is_connected():
            return []
        if self._available_symbols_cache is not None:
            return list(self._available_symbols_cache)
        raw = self._mt5.symbols_get()
        if not raw:
            return []
        names = [str(getattr(s, "name", "")) for s in raw if getattr(s, "name", "")]
        self._available_symbols_cache = names
        return list(names)

    def get_account_snapshot(self) -> Optional[BrokerAccountSnapshot]:
        if not self.is_connected():
            return None
        info = self._mt5.account_info()
        if info is None:
            return None
        return BrokerAccountSnapshot(
            account_id=self.account_id,
            broker_name=self.broker_name,
            login=int(getattr(info, "login", 0) or 0),
            server=str(getattr(info, "server", "") or ""),
            currency=str(getattr(info, "currency", "USD") or "USD"),
            balance=float(getattr(info, "balance", 0.0) or 0.0),
            equity=float(getattr(info, "equity", 0.0) or 0.0),
            margin=float(getattr(info, "margin", 0.0) or 0.0),
            free_margin=float(getattr(info, "margin_free", 0.0) or 0.0),
            margin_level_pct=float(getattr(info, "margin_level", 0.0) or 0.0),
            leverage=int(getattr(info, "leverage", 0) or 0),
            trade_allowed=bool(getattr(info, "trade_allowed", False)),
            company=str(getattr(info, "company", "") or ""),
            is_mock=False,
        )

    def get_symbol_spec(self, canonical_symbol: str) -> Optional[BrokerSymbolSpec]:
        if not self.is_connected():
            return None
        avail = self.get_available_symbols()
        broker_sym = self.map_symbol(canonical_symbol, avail or None)
        sinfo = self._mt5.symbol_info(broker_sym)
        if sinfo is None:
            try:
                self._mt5.symbol_select(broker_sym, True)
                sinfo = self._mt5.symbol_info(broker_sym)
            except Exception:
                sinfo = None
        if sinfo is None:
            return None

        tick_size = float(getattr(sinfo, "trade_tick_size", 0.0) or getattr(sinfo, "point", 0.0) or 0.0)
        tick_value = float(getattr(sinfo, "trade_tick_value", 0.0) or 0.0)
        swap_long = getattr(sinfo, "swap_long", None)
        swap_short = getattr(sinfo, "swap_short", None)
        return BrokerSymbolSpec(
            canonical_symbol=canonical_symbol.upper(),
            broker_symbol=broker_sym,
            contract_size=float(getattr(sinfo, "trade_contract_size", 0.0) or 0.0),
            volume_min=float(getattr(sinfo, "volume_min", 0.0) or 0.0),
            volume_max=float(getattr(sinfo, "volume_max", 0.0) or 0.0),
            volume_step=float(getattr(sinfo, "volume_step", 0.0) or 0.0),
            tick_size=tick_size,
            tick_value=tick_value,
            digits=int(getattr(sinfo, "digits", 0) or 0),
            spread_points=float(getattr(sinfo, "spread", 0.0) or 0.0),
            stop_level_points=float(getattr(sinfo, "trade_stops_level", 0.0) or 0.0),
            freeze_level_points=float(getattr(sinfo, "trade_freeze_level", 0.0) or 0.0),
            commission_per_lot_usd=0.0,
            swap_long_points=float(swap_long) if swap_long is not None else None,
            swap_short_points=float(swap_short) if swap_short is not None else None,
            swap_rollover3days=int(getattr(sinfo, "swap_rollover3days", 3) or 3),
            swap_is_estimated=False,
            margin_initial_per_lot_usd=float(getattr(sinfo, "margin_initial", 0.0) or 0.0),
        )

    def get_tick(self, canonical_symbol: str) -> Optional[BrokerTick]:
        if not self.is_connected():
            return None
        avail = self.get_available_symbols()
        broker_sym = self.map_symbol(canonical_symbol, avail or None)
        t = self._mt5.symbol_info_tick(broker_sym)
        if t is None:
            return None
        time_msc = getattr(t, "time_msc", 0) or 0
        if time_msc > 0:
            ts = datetime.fromtimestamp(float(time_msc) / 1000.0, tz=timezone.utc)
        else:
            ts = datetime.fromtimestamp(float(getattr(t, "time", 0) or 0), tz=timezone.utc)
        return BrokerTick(
            canonical_symbol=canonical_symbol.upper(),
            broker_symbol=broker_sym,
            bid=float(getattr(t, "bid", 0.0) or 0.0),
            ask=float(getattr(t, "ask", 0.0) or 0.0),
            timestamp_utc=ts,
            volume=float(getattr(t, "volume", 0.0) or 0.0),
        )

    def get_open_positions(self, magic_number: Optional[int] = None) -> List[BrokerPosition]:
        if not self.is_connected():
            return []
        raw = self._mt5.positions_get()
        if not raw:
            return []
        out: List[BrokerPosition] = []
        for pos in raw:
            pos_magic = int(getattr(pos, "magic", 0) or 0)
            if magic_number is not None and pos_magic != magic_number:
                continue
            bsym = str(getattr(pos, "symbol", "") or "")
            ptype = int(getattr(pos, "type", 0) or 0)
            out.append(
                BrokerPosition(
                    ticket=int(getattr(pos, "ticket", 0) or 0),
                    account_id=self.account_id,
                    canonical_symbol=self.unmap_symbol(bsym),
                    broker_symbol=bsym,
                    direction="BUY" if ptype == 0 else "SELL",
                    volume=float(getattr(pos, "volume", 0.0) or 0.0),
                    open_price=float(getattr(pos, "price_open", 0.0) or 0.0),
                    stop_loss=float(getattr(pos, "sl", 0.0) or 0.0),
                    take_profit=float(getattr(pos, "tp", 0.0) or 0.0),
                    unrealized_pnl_usd=float(getattr(pos, "profit", 0.0) or 0.0),
                    magic_number=pos_magic,
                    comment=str(getattr(pos, "comment", "") or ""),
                )
            )
        return out


class OctaAdapter(MT5ReadOnlyAdapter):
    """Genuine read-only MT5 adapter for Octa (~$205 reference balance)."""

    OCTA_SYMBOL_ALIASES: Dict[str, tuple[str, ...]] = {
        "XAUUSD": ("XAUUSD", "XAUUSD.oct"),
        "EURUSD": ("EURUSD", "EURUSD.oct"),
        "GBPUSD": ("GBPUSD", "GBPUSD.oct"),
        "USDJPY": ("USDJPY", "USDJPY.oct"),
        "NAS100": ("NAS100", "USTEC", "NDX100"),
        "US30": ("US30", "DJ30"),
        "BTCUSD": ("BTCUSD", "BTCUSD.oct"),
    }

    def __init__(
        self,
        account_id: str = "octa_primary",
        login: int = 0,
        server: str = "OctaFX-Real",
        password_env_var: str = "OCTA_MT5_PASSWORD",
        terminal_path: str = r"C:\MT5_Terminals\Octa\terminal64.exe",
        portable_data_dir: str = r"C:\MT5_Terminals\Octa",
        mt5_module: Optional[Any] = None,
    ) -> None:
        super().__init__(
            account_id=account_id,
            broker_name="octa",
            login=login,
            server=server,
            company_substring="Octa",
            password_env_var=password_env_var,
            terminal_path=terminal_path,
            portable_data_dir=portable_data_dir,
            symbol_aliases=self.OCTA_SYMBOL_ALIASES,
            mt5_module=mt5_module,
        )


class VantageAdapter(MT5ReadOnlyAdapter):
    """Genuine read-only MT5 adapter for Vantage (~$207 reference balance)."""

    VANTAGE_SYMBOL_ALIASES: Dict[str, tuple[str, ...]] = {
        "XAUUSD": ("XAUUSD", "XAUUSD+"),
        "EURUSD": ("EURUSD", "EURUSD+"),
        "GBPUSD": ("GBPUSD", "GBPUSD+"),
        "USDJPY": ("USDJPY", "USDJPY+"),
        "NAS100": ("NAS100", "NAS100+"),
        "US30": ("US30", "DJ30", "US30+"),
        "BTCUSD": ("BTCUSD", "BTCUSD+"),
    }

    def __init__(
        self,
        account_id: str = "vantage_primary",
        login: int = 0,
        server: str = "VantageInternational-Live",
        password_env_var: str = "VANTAGE_MT5_PASSWORD",
        terminal_path: str = r"C:\MT5_Terminals\Vantage\terminal64.exe",
        portable_data_dir: str = r"C:\MT5_Terminals\Vantage",
        mt5_module: Optional[Any] = None,
    ) -> None:
        super().__init__(
            account_id=account_id,
            broker_name="vantage",
            login=login,
            server=server,
            company_substring="Vantage",
            password_env_var=password_env_var,
            terminal_path=terminal_path,
            portable_data_dir=portable_data_dir,
            symbol_aliases=self.VANTAGE_SYMBOL_ALIASES,
            mt5_module=mt5_module,
        )


class MockBrokerAdapter(BrokerAdapter):
    """
    Deterministic in-memory mock broker adapter for unit tests (`is_mock=True`).
    Never confused with real MT5 connectivity.
    """

    is_mock: bool = True

    DEFAULT_SPECS: Dict[str, Dict[str, float | int]] = {
        "XAUUSD": {"contract_size": 100.0, "volume_min": 0.01, "volume_max": 50.0, "volume_step": 0.01, "tick_size": 0.01, "tick_value": 1.0, "digits": 2, "commission": 0.0, "swap_long": -5.0, "swap_short": 1.0, "margin_per_lot": 400.0},
        "EURUSD": {"contract_size": 100000.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01, "tick_size": 0.00001, "tick_value": 1.0, "digits": 5, "commission": 0.0, "swap_long": -4.0, "swap_short": 1.5, "margin_per_lot": 220.0},
        "GBPUSD": {"contract_size": 100000.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01, "tick_size": 0.00001, "tick_value": 1.0, "digits": 5, "commission": 0.0, "swap_long": -3.5, "swap_short": 0.8, "margin_per_lot": 260.0},
        "USDJPY": {"contract_size": 100000.0, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01, "tick_size": 0.001, "tick_value": 0.67, "digits": 3, "commission": 0.0, "swap_long": 2.0, "swap_short": -6.0, "margin_per_lot": 200.0},
        "NAS100": {"contract_size": 1.0, "volume_min": 0.01, "volume_max": 50.0, "volume_step": 0.01, "tick_size": 0.01, "tick_value": 0.01, "digits": 2, "commission": 0.0, "swap_long": -2.0, "swap_short": -1.0, "margin_per_lot": 100.0},
        "US30": {"contract_size": 1.0, "volume_min": 0.01, "volume_max": 50.0, "volume_step": 0.01, "tick_size": 0.01, "tick_value": 0.01, "digits": 2, "commission": 0.0, "swap_long": -2.5, "swap_short": -1.0, "margin_per_lot": 180.0},
        "BTCUSD": {"contract_size": 1.0, "volume_min": 0.01, "volume_max": 20.0, "volume_step": 0.01, "tick_size": 0.01, "tick_value": 0.01, "digits": 2, "commission": 0.0, "swap_long": -10.0, "swap_short": -10.0, "margin_per_lot": 300.0},
    }

    DEFAULT_QUOTES: Dict[str, tuple[float, float]] = {
        "XAUUSD": (2650.00, 2650.25),
        "EURUSD": (1.08500, 1.08512),
        "GBPUSD": (1.27100, 1.27115),
        "USDJPY": (150.100, 150.115),
        "NAS100": (21250.00, 21251.80),
        "US30": (44100.00, 44102.50),
        "BTCUSD": (98500.00, 98535.00),
    }

    def __init__(
        self,
        account_id: str,
        broker_name: str = "mock",
        login: int = 10001,
        server: str = "MockBroker-Demo",
        initial_balance: float = 200.0,
        leverage: int = 500,
        symbol_aliases: Optional[Dict[str, Sequence[str]]] = None,
    ) -> None:
        super().__init__(
            account_id=account_id,
            login=login,
            server=server,
            symbol_aliases=symbol_aliases,
        )
        self.broker_name = broker_name
        self.balance = float(initial_balance)
        self.equity = float(initial_balance)
        self.margin = 0.0
        self.leverage = int(leverage)
        self.trade_allowed = True
        self._positions: List[BrokerPosition] = []
        self._custom_specs: Dict[str, BrokerSymbolSpec] = {}
        self._custom_ticks: Dict[str, BrokerTick] = {}
        self._fail_connect = False

    def set_disconnected(self, disconnected: bool = True) -> None:
        self._fail_connect = disconnected
        if disconnected:
            self._connected = False

    def set_symbol_spec(self, canonical_symbol: str, spec: BrokerSymbolSpec) -> None:
        self._custom_specs[canonical_symbol.upper()] = spec

    def set_tick(self, canonical_symbol: str, tick: BrokerTick) -> None:
        self._custom_ticks[canonical_symbol.upper()] = tick

    def set_positions(self, positions: List[BrokerPosition]) -> None:
        self._positions = list(positions)

    def connect(self) -> bool:
        self.verify_shadow_locks()
        if self._fail_connect:
            self._connected = False
            return False
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected and (not self._fail_connect)

    def get_account_snapshot(self) -> Optional[BrokerAccountSnapshot]:
        if not self.is_connected():
            return None
        free_margin = max(0.0, self.equity - self.margin)
        margin_level = (self.equity / self.margin * 100.0) if self.margin > 0.0 else 0.0
        return BrokerAccountSnapshot(
            account_id=self.account_id,
            broker_name=self.broker_name,
            login=self.login,
            server=self.server,
            currency="USD",
            balance=self.balance,
            equity=self.equity,
            margin=self.margin,
            free_margin=free_margin,
            margin_level_pct=margin_level,
            leverage=self.leverage,
            trade_allowed=self.trade_allowed,
            is_mock=True,
        )

    def get_symbol_spec(self, canonical_symbol: str) -> Optional[BrokerSymbolSpec]:
        if not self.is_connected():
            return None
        sym = canonical_symbol.upper()
        if sym in self._custom_specs:
            return self._custom_specs[sym]
        raw = self.DEFAULT_SPECS.get(sym)
        if raw is None:
            return None
        broker_sym = self.map_symbol(sym)
        return BrokerSymbolSpec(
            canonical_symbol=sym,
            broker_symbol=broker_sym,
            contract_size=float(raw["contract_size"]),
            volume_min=float(raw["volume_min"]),
            volume_max=float(raw["volume_max"]),
            volume_step=float(raw["volume_step"]),
            tick_size=float(raw["tick_size"]),
            tick_value=float(raw["tick_value"]),
            digits=int(raw["digits"]),
            commission_per_lot_usd=float(raw["commission"]),
            swap_long_points=float(raw["swap_long"]),
            swap_short_points=float(raw["swap_short"]),
            swap_is_estimated=True,
            margin_initial_per_lot_usd=float(raw["margin_per_lot"]),
        )

    def get_tick(self, canonical_symbol: str) -> Optional[BrokerTick]:
        if not self.is_connected():
            return None
        sym = canonical_symbol.upper()
        if sym in self._custom_ticks:
            return self._custom_ticks[sym]
        quote = self.DEFAULT_QUOTES.get(sym)
        if quote is None:
            return None
        broker_sym = self.map_symbol(sym)
        return BrokerTick(
            canonical_symbol=sym,
            broker_symbol=broker_sym,
            bid=quote[0],
            ask=quote[1],
            timestamp_utc=datetime.now(timezone.utc),
        )

    def get_open_positions(self, magic_number: Optional[int] = None) -> List[BrokerPosition]:
        if not self.is_connected():
            return []
        if magic_number is None:
            return list(self._positions)
        return [p for p in self._positions if p.magic_number == magic_number]


class MockOctaAdapter(MockBrokerAdapter):
    """Explicitly mock Octa adapter for unit tests (`is_mock=True`)."""

    def __init__(
        self,
        account_id: str = "octa_primary",
        login: int = 10001,
        server: str = "OctaFX-Real",
        initial_balance: float = 205.0,
        leverage: int = 500,
    ) -> None:
        super().__init__(
            account_id=account_id,
            broker_name="octa",
            login=login,
            server=server,
            initial_balance=initial_balance,
            leverage=leverage,
            symbol_aliases=OctaAdapter.OCTA_SYMBOL_ALIASES,
        )


class MockVantageAdapter(MockBrokerAdapter):
    """Explicitly mock Vantage adapter for unit tests (`is_mock=True`)."""

    def __init__(
        self,
        account_id: str = "vantage_primary",
        login: int = 10002,
        server: str = "VantageInternational-Live",
        initial_balance: float = 207.0,
        leverage: int = 500,
    ) -> None:
        super().__init__(
            account_id=account_id,
            broker_name="vantage",
            login=login,
            server=server,
            initial_balance=initial_balance,
            leverage=leverage,
            symbol_aliases=VantageAdapter.VANTAGE_SYMBOL_ALIASES,
        )


def create_broker_adapter(
    broker: str,
    account_id: str,
    login: int = 0,
    server: str = "",
    initial_balance: Optional[float] = None,
    use_mock: bool = False,
    terminal_path: str = "",
    portable_data_dir: str = "",
    password_env_var: str = "",
    mt5_module: Optional[Any] = None,
) -> BrokerAdapter:
    """
    Factory returning either a genuine MT5 read-only adapter (`use_mock=False`)
    or an explicit mock adapter (`use_mock=True`).
    """
    key = broker.strip().lower()
    if use_mock:
        if key in ("octa", "octafx"):
            return MockOctaAdapter(
                account_id=account_id,
                login=login or 10001,
                server=server or "OctaFX-Real",
                initial_balance=205.0 if initial_balance is None else float(initial_balance),
            )
        if key in ("vantage", "vantagemarkets"):
            return MockVantageAdapter(
                account_id=account_id,
                login=login or 10002,
                server=server or "VantageInternational-Live",
                initial_balance=207.0 if initial_balance is None else float(initial_balance),
            )
        return MockBrokerAdapter(
            account_id=account_id,
            broker_name=key or "mock",
            login=login or 10000,
            server=server or "MockBroker-Demo",
            initial_balance=200.0 if initial_balance is None else float(initial_balance),
        )

    if key in ("octa", "octafx"):
        return OctaAdapter(
            account_id=account_id,
            login=login,
            server=server or "OctaFX-Real",
            password_env_var=password_env_var or "OCTA_MT5_PASSWORD",
            terminal_path=terminal_path or r"C:\MT5_Terminals\Octa\terminal64.exe",
            portable_data_dir=portable_data_dir or r"C:\MT5_Terminals\Octa",
            mt5_module=mt5_module,
        )
    if key in ("vantage", "vantagemarkets"):
        return VantageAdapter(
            account_id=account_id,
            login=login,
            server=server or "VantageInternational-Live",
            password_env_var=password_env_var or "VANTAGE_MT5_PASSWORD",
            terminal_path=terminal_path or r"C:\MT5_Terminals\Vantage\terminal64.exe",
            portable_data_dir=portable_data_dir or r"C:\MT5_Terminals\Vantage",
            mt5_module=mt5_module,
        )
    return MT5ReadOnlyAdapter(
        account_id=account_id,
        broker_name=key or "mt5",
        login=login,
        server=server,
        password_env_var=password_env_var,
        terminal_path=terminal_path,
        portable_data_dir=portable_data_dir,
        mt5_module=mt5_module,
    )

"""
tests/test_vortex2_multi_account.py — Multi-Account Risk Ledger, Swap & MT5 Read-Only Tests
"""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.execution_lock import (
    ExecutionLockError,
    HARD_DISARMED,
    LIVE_TRADING_ENABLED,
    ORDER_EXECUTION_ENABLED,
    SHADOW_ONLY,
)
from vortex2.multi_account import (
    AccountHealthMonitor,
    AccountHealthStatus,
    AccountProfile,
    AccountStateSynchronizer,
    BrokerPosition,
    BrokerSymbolSpec,
    BrokerTick,
    COMBINED_REFERENCE_CAPITAL_USD,
    DuplicateOrderGuard,
    ExecutionAuditLogger,
    GracefulRecoveryManager,
    INITIAL_CAPITAL_USD,
    LIVE_STRATEGY_QUALIFICATION_STATUS,
    MAX_AGGREGATE_OPEN_RISK_USD,
    MAX_RISK_PER_TRADE_USD,
    MockOctaAdapter,
    MockVantageAdapter,
    MultiAccountPortfolioRiskManager,
    MultiAccountRegistry,
    OctaAdapter,
    OrderIntentStage,
    PortfolioRiskLedger,
    ShadowExecutionSimulator,
    UnifiedMonitor,
    VantageAdapter,
    compute_swap_cost_usd,
    create_broker_adapter,
)
from vortex2.multi_account.runner import run_shadow_cycle
from vortex2.security.execution_firewall import STAGE2_PERMANENTLY_DISARMED


class _FakeMT5Module:
    """Strict protocol double for MetaTrader5 API (no fabricated defaults)."""

    def __init__(self, login=10001, server="OctaFX-Real", company="Octa Markets", balance=205.0, equity=205.0):
        self._login = login
        self._server = server
        self._company = company
        self._balance = balance
        self._equity = equity
        self._connected = False
        self.init_calls = []

    def initialize(self, path="", portable=False):
        self.init_calls.append((path, portable))
        self._connected = True
        return True

    def login(self, login=0, password="", server=""):
        return True

    def shutdown(self):
        self._connected = False

    def last_error(self):
        return (0, "OK")

    def terminal_info(self):
        return SimpleNamespace(connected=self._connected) if self._connected else None

    def account_info(self):
        if not self._connected:
            return None
        return SimpleNamespace(
            login=self._login,
            server=self._server,
            company=self._company,
            currency="USD",
            balance=self._balance,
            equity=self._equity,
            margin=0.0,
            margin_free=self._equity,
            margin_level=0.0,
            leverage=500,
            trade_allowed=False,
        )

    def symbols_get(self):
        return [SimpleNamespace(name="EURUSD"), SimpleNamespace(name="USTEC")]

    def symbol_select(self, sym, enable):
        return True

    def symbol_info(self, sym):
        return SimpleNamespace(
            trade_contract_size=100000.0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            trade_tick_size=0.00001,
            trade_tick_value=1.0,
            digits=5,
            spread=12,
            trade_stops_level=0,
            trade_freeze_level=0,
            swap_long=-4.2,
            swap_short=1.1,
            swap_rollover3days=3,
            margin_initial=220.0,
        )

    def symbol_info_tick(self, sym):
        return SimpleNamespace(
            bid=1.08500,
            ask=1.08512,
            time_msc=int(datetime.now(timezone.utc).timestamp() * 1000),
            volume=1.0,
        )

    def positions_get(self):
        return []


def test_execution_locks_and_qualification_status():
    assert HARD_DISARMED is True
    assert SHADOW_ONLY is True
    assert ORDER_EXECUTION_ENABLED is False
    assert LIVE_TRADING_ENABLED is False
    assert STAGE2_PERMANENTLY_DISARMED is True
    assert INITIAL_CAPITAL_USD == 200.0
    assert COMBINED_REFERENCE_CAPITAL_USD == 412.0
    assert MAX_RISK_PER_TRADE_USD == 1.0
    assert MAX_AGGREGATE_OPEN_RISK_USD == 4.0
    assert LIVE_STRATEGY_QUALIFICATION_STATUS == "NO_ROBUST_EDGE_FOUND_0_OF_7"


def test_real_vs_mock_adapters_identity_and_isolation():
    real_octa = create_broker_adapter("octa", "octa_primary", login=10001)
    real_vantage = create_broker_adapter("vantage", "vantage_primary", login=10002)
    assert isinstance(real_octa, OctaAdapter) and real_octa.is_mock is False
    assert isinstance(real_vantage, VantageAdapter) and real_vantage.is_mock is False

    # Fail closed if terminal_path does not exist on disk
    assert real_octa.connect() is False
    assert real_octa.is_connected() is False
    assert real_octa.get_account_snapshot() is None

    # Real MT5 protocol double: login/server/company verified dynamically
    fake_octa_mt5 = _FakeMT5Module(login=10001, server="OctaFX-Real", company="Octa Markets", balance=205.5, equity=205.5)
    octa_conn = OctaAdapter(
        account_id="octa_real_1",
        login=10001,
        server="OctaFX-Real",
        terminal_path=r"C:\MT5_Terminals\Octa_A\terminal64.exe",
        portable_data_dir=r"C:\MT5_Terminals\Octa_A",
        mt5_module=fake_octa_mt5,
    )
    assert octa_conn.connect() is True
    snap = octa_conn.get_account_snapshot()
    assert snap is not None and snap.is_mock is False and snap.balance == pytest.approx(205.5)
    assert octa_conn.map_symbol("NAS100", octa_conn.get_available_symbols()) == "USTEC"

    # Terminal path isolation: second adapter sharing same portable_data_dir must fail
    octa_dup = OctaAdapter(
        account_id="octa_real_2",
        login=10003,
        server="OctaFX-Real",
        terminal_path=r"C:\MT5_Terminals\Octa_A\terminal64.exe",
        portable_data_dir=r"C:\MT5_Terminals\Octa_A",
        mt5_module=fake_octa_mt5,
    )
    assert octa_dup.connect() is False
    assert "SHARED_TERMINAL_PATH_FORBIDDEN" in octa_dup.last_error
    octa_conn.disconnect()

    # Identity mismatch (wrong login / server) must fail closed
    bad_mt5 = _FakeMT5Module(login=99999, server="Wrong-Server", company="OtherBroker")
    octa_mismatch = OctaAdapter(
        account_id="octa_mismatch",
        login=10001,
        server="OctaFX-Real",
        terminal_path=r"C:\MT5_Terminals\Octa_B\terminal64.exe",
        portable_data_dir=r"C:\MT5_Terminals\Octa_B",
        mt5_module=bad_mt5,
    )
    assert octa_mismatch.connect() is False
    assert "ACCOUNT_IDENTITY_MISMATCH" in octa_mismatch.last_error

    # Live order submission always blocked
    with pytest.raises(ExecutionLockError):
        octa_conn.send_live_order()


def test_required_acceptance_five_trades_39765_and_sixth_rejected():
    """
    Required acceptance test:
    Five simulated trades with combined risk of $3.9765 must produce an authoritative
    aggregate open-risk value of $3.9765. A further request exceeding $4.00 must be rejected.
    """
    reg = MultiAccountRegistry.default_octa_vantage_pair()
    octa_p, vant_p = reg.get("octa_primary"), reg.get("vantage_primary")
    assert octa_p is not None and vant_p is not None

    octa = MockOctaAdapter("octa_primary", initial_balance=205.0)
    vantage = MockVantageAdapter("vantage_primary", initial_balance=207.0)
    octa.connect()
    vantage.connect()

    rm = MultiAccountPortfolioRiskManager()
    sim = ShadowExecutionSimulator(rm, DuplicateOrderGuard(cooldown_seconds=60.0))

    plan = [
        (octa_p, octa, "EURUSD", 0.0007, 0.0014),   # $0.82
        (vant_p, vantage, "EURUSD", 0.0007, 0.0014), # $0.82
        (octa_p, octa, "GBPUSD", 0.0007, 0.0014),   # $0.85
        (vant_p, vantage, "GBPUSD", 0.0007, 0.0014), # $0.85
        (octa_p, octa, "USDJPY", 0.08, 0.16),       # $0.6365
    ]
    for i, (prof, adp, sym, sl, tp) in enumerate(plan):
        intent = sim.execute_shadow_intent(
            profile=prof,
            adapter=adp,
            canonical_symbol=sym,
            direction="BUY",
            stop_distance_price=sl,
            take_profit_distance_price=tp,
            idempotency_key=f"accept_{i}",
        )
        assert intent.stage == OrderIntentStage.CLOSED

    assert rm.total_aggregate_open_risk_usd() == pytest.approx(3.9765, abs=1e-4)

    # 6th trade ($0.6365) would bring total to $4.6130 > $4.00 -> MUST REJECT
    sixth = sim.execute_shadow_intent(
        profile=vant_p,
        adapter=vantage,
        canonical_symbol="USDJPY",
        direction="BUY",
        stop_distance_price=0.08,
        take_profit_distance_price=0.16,
        idempotency_key="accept_5",
    )
    assert sixth.stage == OrderIntentStage.AUDIT_LOGGED
    assert sixth.rejection_reason == "AGGREGATE_PORTFOLIO_RISK_EXCEEDED"
    assert rm.total_aggregate_open_risk_usd() == pytest.approx(3.9765, abs=1e-4)


def test_concurrent_two_account_risk_reservations_and_exits():
    reg = MultiAccountRegistry.default_octa_vantage_pair()
    octa_p, vant_p = reg.get("octa_primary"), reg.get("vantage_primary")
    assert octa_p is not None and vant_p is not None

    octa = MockOctaAdapter("octa_primary", initial_balance=205.0)
    vantage = MockVantageAdapter("vantage_primary", initial_balance=207.0)
    octa.connect()
    vantage.connect()

    rm = MultiAccountPortfolioRiskManager()
    # Cooldown=0 so concurrent threads test the atomic risk ledger, not duplicate cooldown
    sim = ShadowExecutionSimulator(rm, DuplicateOrderGuard(cooldown_seconds=0.0))

    def _submit(idx: int):
        prof, adp = (octa_p, octa) if idx % 2 == 0 else (vant_p, vantage)
        return sim.execute_shadow_intent(
            profile=prof,
            adapter=adp,
            canonical_symbol="EURUSD",
            direction="BUY",
            stop_distance_price=0.0007,  # $0.82 risk
            take_profit_distance_price=0.0014,
            idempotency_key=f"conc_{idx}",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_submit, range(10)))

    closed = [o for o in outcomes if o.stage == OrderIntentStage.CLOSED]
    rejected = [o for o in outcomes if o.rejection_reason == "AGGREGATE_PORTFOLIO_RISK_EXCEEDED"]
    assert len(closed) == 4  # 4 * $0.82 = $3.28 <= $4.00; 5th ($4.10) blocked!
    assert len(rejected) == 6
    assert rm.total_aggregate_open_risk_usd() == pytest.approx(3.28, abs=1e-4)

    # Partial exit and full exit release risk cleanly
    first_id = closed[0].intent_id
    sim.record_partial_exit(first_id, 0.5)
    assert rm.total_aggregate_open_risk_usd() == pytest.approx(2.87, abs=1e-4)
    sim.record_exit(first_id)
    assert rm.total_aggregate_open_risk_usd() == pytest.approx(2.46, abs=1e-4)


def test_partial_fills_cancellations_rejections_and_restart_recovery(tmp_path):
    reg = MultiAccountRegistry.default_octa_vantage_pair()
    octa_p = reg.get("octa_primary")
    assert octa_p is not None
    octa = MockOctaAdapter("octa_primary", initial_balance=205.0)
    octa.connect()

    rm = MultiAccountPortfolioRiskManager()
    sim = ShadowExecutionSimulator(
        rm,
        DuplicateOrderGuard(cooldown_seconds=0.0),
        audit_logger=ExecutionAuditLogger(tmp_path / "audit.jsonl"),
    )

    # Cancelled intent releases reservation
    cancelled = sim.execute_shadow_intent(
        profile=octa_p,
        adapter=octa,
        canonical_symbol="EURUSD",
        direction="BUY",
        stop_distance_price=0.0007,
        take_profit_distance_price=0.0014,
        idempotency_key="cancel_1",
        simulate_cancel=True,
    )
    assert cancelled.rejection_reason == "INTENT_CANCELLED"
    assert rm.total_committed_risk_usd() == 0.0

    # Rejected intent releases reservation
    rejected = sim.execute_shadow_intent(
        profile=octa_p,
        adapter=octa,
        canonical_symbol="EURUSD",
        direction="BUY",
        stop_distance_price=0.0007,
        take_profit_distance_price=0.0014,
        idempotency_key="rej_1",
        simulate_rejection_reason="OFF_QUOTES",
    )
    assert rejected.rejection_reason == "OFF_QUOTES"
    assert rm.total_committed_risk_usd() == 0.0

    # Partial fill commits only 50% of reserved risk
    partial = sim.execute_shadow_intent(
        profile=octa_p,
        adapter=octa,
        canonical_symbol="EURUSD",
        direction="BUY",
        stop_distance_price=0.0007,
        take_profit_distance_price=0.0014,
        idempotency_key="part_1",
        simulate_partial_fill_ratio=0.5,
    )
    assert partial.stage == OrderIntentStage.CLOSED
    assert rm.total_aggregate_open_risk_usd() == pytest.approx(0.41, abs=1e-4)

    # Duplicate intent_id rejected by ledger
    ok_dup, dup_msg = rm.ledger.reserve(
        intent_id=partial.intent_id,
        account_id="octa_primary",
        canonical_symbol="EURUSD",
        risk_usd=0.50,
    )
    assert ok_dup is False and "DUPLICATE_INTENT_ID" in dup_msg

    # Restart recovery restores open risk and clears stale reservations
    saved = rm.ledger.export_state()
    new_ledger = PortfolioRiskLedger()
    new_ledger.reconcile_on_restart(saved)
    assert new_ledger.total_open_risk_usd() == pytest.approx(0.41, abs=1e-4)
    assert new_ledger.total_reserved_usd() == 0.0


def test_swap_financing_costs_and_missing_spec_rejection():
    octa_spec = BrokerSymbolSpec(
        canonical_symbol="EURUSD",
        broker_symbol="EURUSD",
        contract_size=100000.0,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        tick_size=0.00001,
        tick_value=1.0,
        digits=5,
        swap_long_points=-10.0,
        swap_short_points=3.0,
        swap_rollover3days=3,
        swap_is_estimated=False,
    )
    # Negative swap on BUY for 2 days (Mon->Wed: 1 + 1 = 2 nights, or Wed triple = 4 nights)
    neg_swap = compute_swap_cost_usd(
        spec=octa_spec, direction="BUY", volume=0.01, holding_days=2.0, entry_weekday_utc=2
    )
    # Day 0 = Tue (1 night), Day 1 = Wed (3 nights) -> 4 nights * -10 pts * $1 * 0.01 = -$0.40
    assert neg_swap.rollover_nights == 4
    assert neg_swap.signed_swap_usd == pytest.approx(-0.40)
    assert neg_swap.financing_cost_usd == pytest.approx(0.40)

    # Positive swap on SELL -> credit, financing_cost_usd = 0.0
    pos_swap = compute_swap_cost_usd(
        spec=octa_spec, direction="SELL", volume=0.01, holding_days=1.0, entry_weekday_utc=0
    )
    assert pos_swap.signed_swap_usd > 0.0
    assert pos_swap.financing_cost_usd == 0.0

    # Zero swap
    zero_spec = BrokerSymbolSpec(
        canonical_symbol="EURUSD", broker_symbol="EURUSD", contract_size=100000.0,
        volume_min=0.01, volume_max=100.0, volume_step=0.01, tick_size=0.00001,
        tick_value=1.0, digits=5, swap_long_points=0.0, swap_short_points=0.0,
    )
    assert compute_swap_cost_usd(spec=zero_spec, direction="BUY", volume=0.01, holding_days=3.0).financing_cost_usd == 0.0

    # Missing swap spec rejected when require_swap_spec=True
    missing_swap_spec = BrokerSymbolSpec(
        canonical_symbol="EURUSD", broker_symbol="EURUSD", contract_size=100000.0,
        volume_min=0.01, volume_max=100.0, volume_step=0.01, tick_size=0.00001,
        tick_value=1.0, digits=5, swap_long_points=None, swap_short_points=None,
    )
    octa = MockOctaAdapter("octa_primary", initial_balance=205.0)
    octa.connect()
    rm = MultiAccountPortfolioRiskManager()
    dec = rm.evaluate_trade(
        account_id="octa_primary",
        snapshot=octa.get_account_snapshot(),
        spec=missing_swap_spec,
        tick=octa.get_tick("EURUSD"),
        stop_distance_price=0.0007,
        holding_days=1.0,
        require_swap_spec=True,
    )
    assert dec.approved is False
    assert dec.rejection_reason == "MISSING_SWAP_SPEC_BLOCKED"


def test_registry_isolation_monitoring_and_packaging(monkeypatch, tmp_path):
    monkeypatch.setenv("OCTA_MT5_PASSWORD", "SuperSecretOcta123")
    reg = MultiAccountRegistry.default_octa_vantage_pair()
    octa_prof = reg.get("octa_primary")
    assert octa_prof is not None
    safe = octa_prof.to_safe_dict()
    assert "SuperSecretOcta123" not in json.dumps(safe)

    # Recovery checkpoint round-trip + mock runner
    rec_mgr = GracefulRecoveryManager(tmp_path / "ckpt.json")
    rec_mgr.save_state({"status": "ok"})
    assert rec_mgr.load_state() == {"status": "ok"}

    summary = run_shadow_cycle(checkpoint_path=tmp_path / "runner_ckpt.json", use_mock=True)
    assert summary["shadow_only"] is True
    assert summary["combined_balance_usd"] == pytest.approx(412.0)

    root = Path(".")
    for rel in (
        ".env.example",
        ".gitignore",
        ".python-version",
        "accounts.example.json",
        "requirements.txt",
        "scripts/windows/install_windows.ps1",
        "scripts/windows/setup_environment.ps1",
        "scripts/windows/preflight_windows.ps1",
        "scripts/windows/start_vortex_shadow.ps1",
        "scripts/windows/stop_vortex.ps1",
        "scripts/windows/health_check.ps1",
    ):
        assert (root / rel).exists(), f"Missing deliverable: {rel}"

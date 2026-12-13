"""
vortex2/multi_account/runner.py — Shadow-Only Multi-Account Runner

Runs read-only/shadow health & portfolio risk checks for Octa (~$205) and
Vantage (~$207) without ever submitting real broker orders.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path

from app.execution_lock import (
    HARD_DISARMED,
    LIVE_TRADING_ENABLED,
    ORDER_EXECUTION_ENABLED,
    SHADOW_ONLY,
)
from vortex2.multi_account.account_management import (
    AccountHealthMonitor,
    AccountStateSynchronizer,
    MultiAccountRegistry,
)
from vortex2.multi_account.broker_adapter import create_broker_adapter
from vortex2.multi_account.monitoring import GracefulRecoveryManager, UnifiedMonitor
from vortex2.multi_account.portfolio_risk import (
    LIVE_STRATEGY_QUALIFICATION_STATUS,
    MultiAccountPortfolioRiskManager,
)
from vortex2.security.execution_firewall import STAGE2_PERMANENTLY_DISARMED


def run_shadow_cycle(
    checkpoint_path: Path = Path("logs/multi_account_checkpoint.json"),
    use_mock: bool = False,
) -> dict:
    if not (
        HARD_DISARMED
        and SHADOW_ONLY
        and (not ORDER_EXECUTION_ENABLED)
        and (not LIVE_TRADING_ENABLED)
        and STAGE2_PERMANENTLY_DISARMED
    ):
        raise RuntimeError("Execution locks violated; aborting shadow runner")

    accounts_file = Path("accounts.json")
    if accounts_file.exists():
        registry = MultiAccountRegistry.from_json_file(accounts_file)
    else:
        registry = MultiAccountRegistry.default_octa_vantage_pair()

    health_mon = AccountHealthMonitor()
    sync = AccountStateSynchronizer()
    risk_mgr = MultiAccountPortfolioRiskManager()
    monitor = UnifiedMonitor()
    recovery = GracefulRecoveryManager(checkpoint_path)

    account_reports = {}
    for profile in registry.list_profiles(enabled_only=True):
        adapter = create_broker_adapter(
            broker=profile.broker,
            account_id=profile.account_id,
            login=profile.login,
            server=profile.server,
            initial_balance=profile.reference_balance_usd,
            use_mock=use_mock,
            terminal_path=profile.terminal_path,
            portable_data_dir=profile.portable_data_dir,
            password_env_var=profile.password_env_var,
        )
        adapter.connect()
        tick = adapter.get_tick("XAUUSD")
        health = health_mon.check(adapter, sample_tick=tick)
        recon = sync.reconcile(profile, adapter)
        risk_mgr.update_account_balance(profile.account_id, recon.snapshot_equity_usd)
        account_reports[profile.account_id] = {
            "broker": profile.broker,
            "health": health.status.value,
            "in_sync": recon.in_sync,
            "equity_usd": recon.snapshot_equity_usd,
            "configured_capital_usd": profile.configured_capital_usd,
        }
        adapter.disconnect()

    summary = {
        "shadow_only": True,
        "qualification_status": LIVE_STRATEGY_QUALIFICATION_STATUS,
        "combined_balance_usd": round(risk_mgr.total_combined_balance_usd(), 2),
        "aggregate_open_risk_usd": round(risk_mgr.total_aggregate_open_risk_usd(), 2),
        "accounts": account_reports,
        "system": monitor.summary("."),
    }
    recovery.save_state(summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VORTEX Multi-Account Shadow Runner")
    parser.add_argument("--once", action="store_true", help="Run one shadow cycle and exit")
    parser.add_argument("--interval-seconds", type=int, default=60)
    args = parser.parse_args(argv)

    running = True

    def _handle_sig(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    while running:
        summary = run_shadow_cycle()
        print(json.dumps(summary, sort_keys=True), flush=True)
        if args.once:
            break
        for _ in range(max(1, args.interval_seconds)):
            if not running:
                break
            time.sleep(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())

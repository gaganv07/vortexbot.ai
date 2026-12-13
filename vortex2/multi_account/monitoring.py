"""
vortex2/multi_account/monitoring.py — Unified Monitoring, Alerts & Safe Recovery

Tuned for Windows 11 desktop operation (12 GB RAM profile):
- ResourceWatchdog: Checks RAM, CPU, and free disk space without blocking.
- UnifiedMonitor: Collects account health, open risk, and structured alerts.
- GracefulRecoveryManager: Atomic JSON checkpointing for safe shutdown & restart recovery.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class AlertEvent:
    severity: AlertSeverity
    source: str
    message: str
    timestamp_utc: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class ResourceSnapshot:
    ram_total_gb: float
    ram_used_pct: float
    cpu_pct: float
    disk_free_gb: float
    within_budget: bool
    warnings: tuple[str, ...] = ()


class ResourceWatchdog:
    """Monitors Windows 11 desktop 12 GB RAM profile, CPU, and disk capacity."""

    def __init__(
        self,
        max_ram_used_pct: float = 85.0,
        min_disk_free_gb: float = 5.0,
        target_ram_profile_gb: float = 12.0,
    ) -> None:
        self.max_ram_used_pct = float(max_ram_used_pct)
        self.min_disk_free_gb = float(min_disk_free_gb)
        self.target_ram_profile_gb = float(target_ram_profile_gb)

    def sample(self, root_path: str = ".") -> ResourceSnapshot:
        vm = psutil.virtual_memory()
        ram_total_gb = vm.total / (1024 ** 3)
        ram_used_pct = float(vm.percent)
        cpu_pct = float(psutil.cpu_percent(interval=None))
        usage = shutil.disk_usage(root_path)
        disk_free_gb = usage.free / (1024 ** 3)

        warnings: List[str] = []
        if ram_used_pct > self.max_ram_used_pct:
            warnings.append(f"HIGH_RAM_USAGE:{ram_used_pct:.1f}%")
        if disk_free_gb < self.min_disk_free_gb:
            warnings.append(f"LOW_DISK_SPACE:{disk_free_gb:.2f}GB")

        return ResourceSnapshot(
            ram_total_gb=round(ram_total_gb, 2),
            ram_used_pct=round(ram_used_pct, 2),
            cpu_pct=round(cpu_pct, 2),
            disk_free_gb=round(disk_free_gb, 2),
            within_budget=(len(warnings) == 0),
            warnings=tuple(warnings),
        )


class UnifiedMonitor:
    """Aggregates alerts and system telemetry across all managed accounts."""

    def __init__(self, watchdog: Optional[ResourceWatchdog] = None) -> None:
        self.watchdog = watchdog or ResourceWatchdog()
        self.alerts: List[AlertEvent] = []

    def emit(self, severity: AlertSeverity, source: str, message: str) -> AlertEvent:
        evt = AlertEvent(severity=severity, source=source, message=message)
        self.alerts.append(evt)
        return evt

    def summary(self, root_path: str = ".") -> Dict[str, Any]:
        res = self.watchdog.sample(root_path=root_path)
        if not res.within_budget:
            for warn in res.warnings:
                self.emit(AlertSeverity.WARNING, "ResourceWatchdog", warn)
        return {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "ram_total_gb": res.ram_total_gb,
            "ram_used_pct": res.ram_used_pct,
            "cpu_pct": res.cpu_pct,
            "disk_free_gb": res.disk_free_gb,
            "within_budget": res.within_budget,
            "alert_count": len(self.alerts),
        }


class GracefulRecoveryManager:
    """Atomic checkpoint persistence for clean shutdown and crash recovery."""

    def __init__(self, checkpoint_path: Path) -> None:
        self.checkpoint_path = Path(checkpoint_path)

    def save_state(self, state: Dict[str, Any]) -> Path:
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "saved_at_utc": datetime.now(timezone.utc).isoformat(),
            "pid": os.getpid(),
            "state": state,
        }
        tmp_path = self.checkpoint_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, self.checkpoint_path)
        return self.checkpoint_path

    def load_state(self) -> Optional[Dict[str, Any]]:
        if not self.checkpoint_path.exists():
            return None
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "state" in data:
                return data["state"]
        except (OSError, json.JSONDecodeError):
            return None
        return None

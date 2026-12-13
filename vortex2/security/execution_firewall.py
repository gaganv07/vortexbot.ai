"""
vortex2/security/execution_firewall.py — Independent Out-of-Band Execution Firewall (SEC-04)

This module establishes an execution-authorization boundary completely isolated
from ML model training, registry promotion, feature pipelines, and ensemble logic.

Invariant in Stage 2:
  The firewall is PERMANENTLY DISARMED (`STAGE2_PERMANENTLY_DISARMED = True`).
  Even if an external caller constructs a signed HMAC ExecutionAuthorizationToken,
  the firewall combines:
    1. app.execution_lock invariants (HARD_DISARMED, SHADOW_ONLY, etc.)
    2. Stage-level permanent disarm switch
    3. Namespace isolation check (blocks calls from ML/training stacks)
    4. Independent out-of-band HMAC token verification (for post-Stage-10 readiness only)
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from app.execution_lock import (
    HARD_DISARMED,
    LIVE_TRADING_ENABLED,
    ORDER_EXECUTION_ENABLED,
    SHADOW_ONLY,
    block_if_locked,
)

logger = logging.getLogger(__name__)

# Permanently True in VORTEX AI 2.0 Stage 2 — never mutated by ML/training code.
STAGE2_PERMANENTLY_DISARMED: bool = True

_FORBIDDEN_CALLER_MODULES = (
    "vortex2.models",
    "vortex2.training",
    "vortex2.features",
    "vortex2.benchmarks",
    "vortex2.ensemble",
    "vortex2.labels",
    "app.ml_layer",
    "app.ml_audit",
    "app.trade_quality",
    "research.",
)

# Thread-safe replay resistance cache mapping (issuer, nonce) -> expires_at_epoch
_REPLAY_LOCK = threading.Lock()
_USED_NONCES: Dict[Tuple[str, str], int] = {}


class ExecutionFirewallError(RuntimeError):
    """Raised whenever an action violates the execution firewall."""


@dataclass(frozen=True)
class ExecutionAuthorizationToken:
    """
    Out-of-band signed execution authorization artifact.
    Cannot be constructed safely without the isolated operator secret `EXECUTION_AUTH_SECRET`.
    """

    issuer: str
    scope: str               # e.g., "SHADOW_ONLY" | "DEMO_AUTHORIZED" | "LIVE_AUTHORIZED"
    issued_at_epoch: int
    expires_at_epoch: int
    nonce: str
    signature_hex: str

    def canonical_payload(self) -> bytes:
        body = {
            "issuer": self.issuer,
            "scope": self.scope,
            "issued_at_epoch": int(self.issued_at_epoch),
            "expires_at_epoch": int(self.expires_at_epoch),
            "nonce": self.nonce,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @classmethod
    def sign(
        cls,
        *,
        secret: str,
        issuer: str,
        scope: str,
        ttl_seconds: int = 300,
        nonce: str = "",
        now_epoch: Optional[int] = None,
    ) -> "ExecutionAuthorizationToken":
        if not secret or len(secret) < 16:
            raise ValueError("Operator signing secret must be at least 16 characters")
        now_ts = int(now_epoch if now_epoch is not None else time.time())
        exp_ts = now_ts + max(1, int(ttl_seconds))
        nonce_val = nonce or hashlib.sha256(f"{issuer}:{now_ts}:{os.getpid()}".encode()).hexdigest()[:16]
        token = cls(
            issuer=issuer,
            scope=scope,
            issued_at_epoch=now_ts,
            expires_at_epoch=exp_ts,
            nonce=nonce_val,
            signature_hex="",
        )
        sig = hmac.new(secret.encode("utf-8"), token.canonical_payload(), hashlib.sha256).hexdigest()
        return cls(
            issuer=issuer,
            scope=scope,
            issued_at_epoch=now_ts,
            expires_at_epoch=exp_ts,
            nonce=nonce_val,
            signature_hex=sig,
        )


@dataclass(frozen=True)
class FirewallDecision:
    allowed: bool
    reason_code: str
    message: str
    posture: str
    timestamp_utc: str


class ExecutionFirewall:
    """
    Independent fail-closed gate guarding every broker order capability.
    """

    @staticmethod
    def status() -> Dict[str, Any]:
        return {
            "HARD_DISARMED": HARD_DISARMED,
            "SHADOW_ONLY": SHADOW_ONLY,
            "ORDER_EXECUTION_ENABLED": ORDER_EXECUTION_ENABLED,
            "LIVE_TRADING_ENABLED": LIVE_TRADING_ENABLED,
            "STAGE2_PERMANENTLY_DISARMED": STAGE2_PERMANENTLY_DISARMED,
            "posture": "PERMANENTLY_DISARMED_SHADOW_ONLY",
        }

    @staticmethod
    def verify_caller_isolation(stack_frames: Optional[Iterable[Any]] = None) -> Tuple[bool, str]:
        """Reject any call chain originating inside ML training/model/research stacks."""
        frames = stack_frames if stack_frames is not None else inspect.stack()
        for fr in frames:
            mod_name = ""
            if hasattr(fr, "frame"):
                mod_name = fr.frame.f_globals.get("__name__", "") or ""
            elif isinstance(fr, str):
                mod_name = fr
            for bad_prefix in _FORBIDDEN_CALLER_MODULES:
                if mod_name == bad_prefix.rstrip(".") or mod_name.startswith(bad_prefix):
                    return False, f"FIREWALL_ISOLATION_VIOLATION: Forbidden caller module '{mod_name}'"
        return True, "OK"

    @staticmethod
    def clear_replay_cache() -> None:
        """Reset in-memory nonce replay cache (isolated unit testing helper)."""
        with _REPLAY_LOCK:
            _USED_NONCES.clear()

    @staticmethod
    def verify_token(
        token: Optional[ExecutionAuthorizationToken],
        *,
        secret: Optional[str] = None,
        now_epoch: Optional[int] = None,
        consume_nonce: bool = True,
    ) -> Tuple[bool, str]:
        """Verify out-of-band HMAC authorization token independently with replay resistance."""
        if token is None:
            return False, "AUTH_TOKEN_MISSING"
        op_secret = (secret if secret is not None else os.getenv("EXECUTION_AUTH_SECRET", "")).strip()
        if len(op_secret) < 16:
            return False, "EXECUTION_AUTH_SECRET_UNCONFIGURED"
        if not token.nonce or len(token.nonce.strip()) < 8:
            return False, "AUTH_TOKEN_NONCE_INVALID"
        now_ts = int(now_epoch if now_epoch is not None else time.time())
        if token.expires_at_epoch <= now_ts or token.issued_at_epoch > now_ts + 30:
            return False, "AUTH_TOKEN_EXPIRED_OR_FUTURE"
        if token.scope == "SHADOW_ONLY":
            return False, "AUTH_TOKEN_SCOPE_IS_SHADOW_ONLY"
        expected_sig = hmac.new(
            op_secret.encode("utf-8"),
            token.canonical_payload(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(token.signature_hex, expected_sig):
            return False, "AUTH_TOKEN_SIGNATURE_INVALID"
        replay_key = (token.issuer, token.nonce)
        with _REPLAY_LOCK:
            expired = [k for k, exp in _USED_NONCES.items() if exp <= now_ts]
            for k in expired:
                _USED_NONCES.pop(k, None)
            if replay_key in _USED_NONCES:
                return False, "AUTH_TOKEN_REPLAY_DETECTED"
            if consume_nonce:
                _USED_NONCES[replay_key] = int(token.expires_at_epoch)
        return True, "TOKEN_VALID"

    @classmethod
    def authorize(
        cls,
        *,
        action: str,
        symbol: str = "",
        token: Optional[ExecutionAuthorizationToken] = None,
        secret: Optional[str] = None,
        now_epoch: Optional[int] = None,
    ) -> FirewallDecision:
        """
        Evaluate whether an execution request is permitted.
        In Stage 2, this ALWAYS returns allowed=False (fail closed).
        """
        now_iso = datetime.now(timezone.utc).isoformat()

        isolated, iso_reason = cls.verify_caller_isolation()
        if not isolated:
            logger.critical(f"[FIREWALL] Blocked direct ML/research call to '{action}': {iso_reason}")
            return FirewallDecision(
                allowed=False,
                reason_code="ML_ISOLATION_VIOLATION",
                message=iso_reason,
                posture="PERMANENTLY_DISARMED_SHADOW_ONLY",
                timestamp_utc=now_iso,
            )

        locked, lock_reason = block_if_locked(action=action, symbol=symbol)
        if locked:
            return FirewallDecision(
                allowed=False,
                reason_code="EXECUTION_LOCKED",
                message=lock_reason,
                posture="PERMANENTLY_DISARMED_SHADOW_ONLY",
                timestamp_utc=now_iso,
            )

        if STAGE2_PERMANENTLY_DISARMED:
            return FirewallDecision(
                allowed=False,
                reason_code="FIREWALL_STAGE2_DISARMED",
                message="VORTEX 2.0 Stage 2 execution firewall is permanently disarmed.",
                posture="PERMANENTLY_DISARMED_SHADOW_ONLY",
                timestamp_utc=now_iso,
            )

        tok_ok, tok_reason = cls.verify_token(token, secret=secret, now_epoch=now_epoch)
        if not tok_ok:
            return FirewallDecision(
                allowed=False,
                reason_code=tok_reason,
                message=f"Execution authorization denied: {tok_reason}",
                posture="LOCKED_NO_AUTH_TOKEN",
                timestamp_utc=now_iso,
            )

        # Defense in depth: Stage 2 cannot be unlocked by any code path here.
        return FirewallDecision(
            allowed=False,
            reason_code="FAIL_CLOSED_DEFAULT",
            message="Fail-closed safety guard active.",
            posture="PERMANENTLY_DISARMED_SHADOW_ONLY",
            timestamp_utc=now_iso,
        )

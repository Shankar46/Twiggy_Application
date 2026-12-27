"""Confirmation gate between preview_order and place_order (M3, M5).

Amounts are integer paise. Includes both an in-memory gate (for pure unit tests)
and a DB-backed gate (survives restarts and concurrent requests).
"""
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

HIGH_VALUE_PAISE = 2000 * 100  # brief: ask again above Rs 2,000


class ConfirmationError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Line:
    dish_id: str
    quantity: int
    unit_price_paise: int


def total_paise(lines) -> int:
    return sum(l.quantity * l.unit_price_paise for l in lines)


def fingerprint(lines) -> str:
    rows = sorted((l.dish_id, l.quantity, l.unit_price_paise) for l in lines)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


class ConfirmationGate:
    def __init__(self, ttl_seconds: int, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._clock = clock
        self._pending = {}  # id -> (user_id, fingerprint, expires_at)
        self._lock = threading.Lock()

    def preview(self, user_id: str, lines) -> str:
        if not lines or any(l.quantity < 1 for l in lines):
            raise ConfirmationError("INVALID_CART")
        cid = secrets.token_urlsafe(24)
        with self._lock:
            self._pending[cid] = (user_id, fingerprint(lines), self._clock() + self._ttl)
        return cid

    def consume(self, cid: str, user_id: str, lines, high_value_confirmed: bool = False) -> None:
        """Return only if the order may be placed. Each id works once."""
        with self._lock:
            entry = self._pending.get(cid)
            if entry is None or entry[0] != user_id:
                raise ConfirmationError("UNKNOWN_CONFIRMATION")
            _, previewed, expires_at = entry
            if self._clock() >= expires_at:
                del self._pending[cid]
                raise ConfirmationError("EXPIRED")
            if fingerprint(lines) != previewed:
                del self._pending[cid]
                raise ConfirmationError("CART_CHANGED")
            if total_paise(lines) > HIGH_VALUE_PAISE and not high_value_confirmed:
                raise ConfirmationError("HIGH_VALUE_NEEDS_SECOND_YES")
            del self._pending[cid]


class DbConfirmationGate:
    """Database-backed confirmation gate. Single-use via atomic UPDATE.

    Uses wall-clock time.time() so expiry works across restarts and processes.
    """

    def __init__(self, engine, model, ttl_seconds: int = 300, clock=time.time):
        self._engine = engine
        self._model = model
        self._ttl = ttl_seconds
        self._clock = clock

    def cleanup_expired(self) -> int:
        """Delete stale expired or already-used confirmation rows."""
        now = self._clock()
        with Session(self._engine) as db:
            res = db.execute(
                delete(self._model).where(
                    (self._model.expires_at <= now) | (self._model.used.is_(True))
                )
            )
            db.commit()
            return res.rowcount or 0

    def preview(self, user_id: str, lines) -> str:
        if not lines or any(l.quantity < 1 for l in lines):
            raise ConfirmationError("INVALID_CART")
        cid = secrets.token_urlsafe(24)
        now = self._clock()
        with Session(self._engine) as db:
            db.execute(
                delete(self._model).where(
                    (self._model.expires_at <= now) | (self._model.used.is_(True))
                )
            )
            db.add(self._model(
                id=cid,
                user_id=str(user_id),
                fingerprint=fingerprint(lines),
                expires_at=now + self._ttl,
                used=False,
            ))
            db.commit()
        return cid

    def consume(self, cid: str, user_id: str, lines, high_value_confirmed: bool = False) -> None:
        now = self._clock()
        with Session(self._engine) as db:
            entry = db.get(self._model, cid)
            if entry is None or entry.user_id != str(user_id) or entry.used:
                raise ConfirmationError("UNKNOWN_CONFIRMATION")
            if now >= entry.expires_at:
                db.execute(update(self._model).where(self._model.id == cid).values(used=True))
                db.commit()
                raise ConfirmationError("EXPIRED")
            if fingerprint(lines) != entry.fingerprint:
                db.execute(update(self._model).where(self._model.id == cid).values(used=True))
                db.commit()
                raise ConfirmationError("CART_CHANGED")
            if total_paise(lines) > HIGH_VALUE_PAISE and not high_value_confirmed:
                raise ConfirmationError("HIGH_VALUE_NEEDS_SECOND_YES")
            res = db.execute(
                update(self._model)
                .where(self._model.id == cid, self._model.user_id == str(user_id),
                       self._model.used.is_(False))
                .values(used=True)
            )
            db.commit()
            if res.rowcount != 1:
                raise ConfirmationError("UNKNOWN_CONFIRMATION")

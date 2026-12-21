import hashlib
import secrets
import threading
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


# Checked when the email is unknown, so that login takes the same time either way.
_UNKNOWN_USER_HASH = hash_password(secrets.token_urlsafe())


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        _hasher.verify(password_hash or _UNKNOWN_USER_HASH, password)
    except VerifyMismatchError:
        return False
    return password_hash is not None


def create_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Only this hash is stored, so a leaked database cannot be used to log in."""
    return hashlib.sha256(token.encode()).hexdigest()


class LoginLimiter:
    """Block an email after too many failed logins in a period.

    Attempts are kept in memory, so this works for one backend process and
    starts again when the backend restarts.
    """

    def __init__(self, max_attempts: int, period_seconds: float, clock=time.monotonic):
        self._max_attempts = max_attempts
        self._period = period_seconds
        self._clock = clock
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def try_attempt(self, email: str) -> bool:
        """Count an attempt before the password check. False means blocked."""
        key = email.lower()
        with self._lock:
            oldest_allowed = self._clock() - self._period
            # Attempts are in time order, so the last one shows if any are recent.
            self._attempts = {
                name: times
                for name, times in self._attempts.items()
                if times[-1] > oldest_allowed
            }
            recent = [t for t in self._attempts.get(key, []) if t > oldest_allowed]
            if len(recent) >= self._max_attempts:
                return False
            self._attempts[key] = [*recent, self._clock()]
            return True

    def reset(self, email: str) -> None:
        with self._lock:
            self._attempts.pop(email.lower(), None)

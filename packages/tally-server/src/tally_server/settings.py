"""Server configuration from environment variables (all prefixed TALLY_)."""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _feed_stale_days() -> dict[str, int]:
    """Calendar-day limits, overridable per feed kind in the server environment."""
    defaults = {"simplefin": 7, "bitcoin": 2, "strike": 2, "stripe": 2, "paypal": 2}
    for kind in defaults:
        raw = os.environ.get(f"TALLY_FEED_STALE_DAYS_{kind.upper()}")
        if raw is not None:
            days = int(raw)
            if days < 1 or days > 365:
                raise ValueError(f"TALLY_FEED_STALE_DAYS_{kind.upper()} must be between 1 and 365")
            defaults[kind] = days
    return defaults


def _bitcoin_tip_max_age_hours() -> int:
    """How old a mainnet node's newest block may be at refresh before the node counts as behind (#191)."""
    hours = int(os.environ.get("TALLY_BITCOIN_TIP_MAX_AGE_HOURS", "3"))
    if hours < 1 or hours > 720:
        raise ValueError("TALLY_BITCOIN_TIP_MAX_AGE_HOURS must be between 1 and 720")
    return hours


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@dataclass
class Settings:
    token: str = field(default_factory=lambda: os.environ.get("TALLY_API_TOKEN", ""))
    # The URL people open in a browser (e.g. https://tally.<tailnet>.ts.net). Passkeys need it: WebAuthn binds every
    # credential to an origin and a relying-party id, and browsers only offer it on https (or localhost).
    public_url: str = field(default_factory=lambda: os.environ.get("TALLY_PUBLIC_URL", ""))
    bind_host: str = field(default_factory=lambda: os.environ.get("TALLY_BIND", "127.0.0.1:8420").rsplit(":", 1)[0])
    bind_port: int = field(
        default_factory=lambda: int(os.environ.get("TALLY_BIND", "127.0.0.1:8420").rsplit(":", 1)[1])
    )
    journal_dir: Path = field(default_factory=lambda: Path(os.environ.get("TALLY_JOURNAL_DIR", "./data/journal")))
    git_commit: bool = field(default_factory=lambda: _env_bool("TALLY_GIT_COMMIT", True))
    db_path: str = field(default_factory=lambda: os.environ.get("TALLY_DB", "./data/tally.db"))
    secrets_dir: Path = field(default_factory=lambda: Path(os.environ.get("TALLY_SECRETS_DIR", "./data/secrets")))
    inbox_dir: Path = field(default_factory=lambda: Path(os.environ.get("TALLY_INBOX_DIR", "./data/inbox")))
    dist_dir: Path = field(default_factory=lambda: Path(os.environ.get("TALLY_DIST_DIR", "./data/dist")))
    scheduler: str = field(default_factory=lambda: os.environ.get("TALLY_SCHEDULER", "off"))
    sync_daily_budget: int = field(default_factory=lambda: int(os.environ.get("TALLY_SYNC_DAILY_BUDGET", "20")))
    feed_stale_days: dict[str, int] = field(default_factory=_feed_stale_days)
    bitcoin_tip_max_age_hours: int = field(default_factory=_bitcoin_tip_max_age_hours)
    today: dt.date | None = field(
        default_factory=lambda: (
            dt.date.fromisoformat(os.environ["TALLY_TODAY"]) if os.environ.get("TALLY_TODAY") else None
        )
    )
    log_level: str = field(default_factory=lambda: os.environ.get("TALLY_LOG_LEVEL", "info"))

    books_dir: Path | None = field(
        default_factory=lambda: Path(os.environ["TALLY_BOOKS_DIR"]) if os.environ.get("TALLY_BOOKS_DIR") else None
    )
    book: str | None = field(default_factory=lambda: os.environ.get("TALLY_BOOK") or None)

    @property
    def registry_dir(self) -> Path:
        return self.books_dir or (
            self.journal_dir.resolve() / ".books"
            if self.db_path == ":memory:"
            else Path(self.db_path).resolve().parent / "books"
        )

    def __post_init__(self) -> None:
        self.public_url = self.public_url.strip().rstrip("/")

    @property
    def main_journal(self) -> Path:
        return self.journal_dir / "main.journal"

    # ------------------------------------------------------------ passkeys
    @property
    def passkeys_enabled(self) -> bool:
        """Passkeys are offered only when TALLY_PUBLIC_URL is set *and* a browser could actually use it there."""
        return bool(self.public_url) and self.passkey_warning is None

    @property
    def rp_id(self) -> str:
        """WebAuthn relying-party id: the public host name, no port."""
        return (urlsplit(self.public_url).hostname or "").lower()

    @property
    def public_host(self) -> str:
        """Host[:port] as a browser writes it in Origin/Host headers: the port only when it is not the default."""
        u = urlsplit(self.public_url)
        host = self.rp_id
        if not host:
            return ""
        try:
            port = u.port
        except ValueError:
            port = None
        if ":" in host:  # IPv6 literal
            host = f"[{host}]"
        default = {"http": 80, "https": 443}.get(u.scheme)
        return host if port is None or port == default else f"{host}:{port}"

    @property
    def origin(self) -> str:
        """The exact origin browsers put in clientDataJSON: scheme + host, port only when non-default."""
        u = urlsplit(self.public_url)
        return f"{u.scheme.lower()}://{self.public_host}" if u.scheme and self.public_host else ""

    @property
    def public_https(self) -> bool:
        return urlsplit(self.public_url).scheme == "https"

    @property
    def passkey_warning(self) -> str | None:
        """Why passkeys cannot work in a browser at this public URL, or None when they can. WebAuthn needs a
        domain-format relying party (no IP literal, loopback included) on a secure context (https, or localhost)."""
        if not self.public_url:
            return None
        host = self.rp_id
        if _is_ip(host):
            return (
                f"TALLY_PUBLIC_URL={self.public_url}: an IP address cannot be a passkey relying party;"
                " use a host name (http://localhost:<port> for local testing)"
            )
        if not self.public_https and host != "localhost":
            return f"TALLY_PUBLIC_URL={self.public_url}: browsers only offer passkeys on https (or localhost)"
        return None

    def validate(self) -> None:
        if not self.token:
            raise SystemExit("TALLY_API_TOKEN is required (any long random string; the agent and UI present it)")
        if self.public_url:
            u = urlsplit(self.public_url)
            if u.scheme not in ("http", "https") or not u.hostname:
                raise SystemExit("TALLY_PUBLIC_URL must be a full URL like https://tally.your-tailnet.ts.net")

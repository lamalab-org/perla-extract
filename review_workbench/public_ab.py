"""Public, loginless A/B study sessions with optional Cloudflare Turnstile CAPTCHA.

Allows global scientific participation on open-access (CC-BY) papers without
creating accounts, while preventing bot spam through:
  1. Optional Cloudflare Turnstile human verification on session creation.
  2. HMAC-signed anonymous participant tokens (no PII stored).
  3. Sliding-window rate limiting keyed by salted client IP hash.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from typing import Any

import jwt

from review_workbench.auth import AuthenticationError

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
ALLOWED_BACKGROUNDS = {
    "pv_researcher",
    "materials_scientist",
    "student",
    "other",
}


def public_ab_enabled() -> bool:
    """Return True when public loginless A/B participation is enabled via env."""

    return os.environ.get("PUBLIC_AB_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def verify_turnstile_token(
    secret_key: str, token: str, remote_ip: str | None = None
) -> None:
    """Verify one Cloudflare Turnstile response token server-side."""

    if not token or not token.strip():
        raise AuthenticationError(
            "Please complete the human verification check before starting.", 403
        )
    form_data = {"secret": secret_key, "response": token.strip()}
    if remote_ip:
        form_data["remoteip"] = remote_ip
    body = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        TURNSTILE_VERIFY_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AuthenticationError(
            "Human verification service could not be reached. Please try again.", 503
        ) from exc
    if not result.get("success"):
        raise AuthenticationError(
            "Human verification failed or expired. Please try again.", 403
        )


class PublicSessionManager:
    """Issue and verify anonymous signed participant sessions for public A/B voting."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        session_secret: str | None = None,
        turnstile_site_key: str | None = None,
        turnstile_secret_key: str | None = None,
        study_title: str | None = None,
        max_votes_per_hour: int = 60,
        turnstile_verifier: Any = None,
    ):
        self.enabled = public_ab_enabled() if enabled is None else enabled
        self.session_secret = (
            session_secret
            or os.environ.get("PUBLIC_AB_SESSION_SECRET", "").strip()
            or os.environ.get("REVIEW_SESSION_SECRET", "").strip()
            or secrets.token_hex(32)
        )
        self.turnstile_site_key = (
            turnstile_site_key
            if turnstile_site_key is not None
            else os.environ.get("TURNSTILE_SITE_KEY", "").strip()
        )
        self.turnstile_secret_key = (
            turnstile_secret_key
            if turnstile_secret_key is not None
            else os.environ.get("TURNSTILE_SECRET_KEY", "").strip()
        )
        self.study_title = (
            study_title
            or os.environ.get("PUBLIC_AB_TITLE", "").strip()
            or "Perovskite Extraction A/B Study"
        )
        self.max_votes_per_hour = max_votes_per_hour
        self._turnstile_verifier = turnstile_verifier or verify_turnstile_token
        self._lock = threading.Lock()
        self._vote_timestamps: dict[str, deque[float]] = defaultdict(deque)

    @property
    def captcha_required(self) -> bool:
        return bool(self.turnstile_site_key and self.turnstile_secret_key)

    def public_config(self, *, total_papers: int = 0) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "captcha_required": self.captcha_required,
            "turnstile_site_key": self.turnstile_site_key if self.captcha_required else "",
            "study_title": self.study_title,
            "total_papers": total_papers,
        }

    def create_session(
        self,
        *,
        turnstile_token: str = "",
        background: str | None = None,
        remote_ip: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if not self.enabled:
            raise AuthenticationError("Public A/B study mode is not enabled.", 403)
        if self.captcha_required:
            self._turnstile_verifier(self.turnstile_secret_key, turnstile_token, remote_ip)
        clean_bg: str | None = None
        if background is not None and str(background).strip():
            candidate = str(background).strip().casefold()
            if candidate not in ALLOWED_BACKGROUNDS:
                raise ValueError(f"unsupported background: {background!r}")
            clean_bg = candidate

        participant_id = f"pub-{secrets.token_hex(8)}"
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": participant_id,
            "scope": "public_ab",
            "bg": clean_bg,
            "iat": now,
            "exp": now + 30 * 86_400,
        }
        token = jwt.encode(claims, self.session_secret, algorithm="HS256")
        return token, {
            "participant_id": participant_id,
            "background": clean_bg,
        }

    def authenticate(self, headers: Any) -> dict[str, Any]:
        if not self.enabled:
            raise AuthenticationError("Public A/B study mode is not enabled.", 403)
        token = self._extract_token(headers)
        if not token:
            raise AuthenticationError("Start an anonymous session to continue.", 401)
        try:
            claims = jwt.decode(
                token,
                self.session_secret,
                algorithms=["HS256"],
                options={"require": ["sub", "exp", "scope"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError(
                "Your anonymous session expired. Please restart.", 401
            ) from exc
        if claims.get("scope") != "public_ab":
            raise AuthenticationError("Invalid public session scope.", 401)
        return {
            "participant_id": str(claims["sub"]),
            "background": claims.get("bg"),
        }

    def check_vote_rate_limit(self, remote_ip: str | None, participant_id: str) -> None:
        """Throttle abusive vote bursts without storing raw IP addresses."""

        if self.max_votes_per_hour <= 0:
            return
        raw_key = f"{remote_ip or 'unknown'}:{participant_id}"
        bucket_key = hashlib.sha256(
            f"{self.session_secret}:{raw_key}".encode("utf-8")
        ).hexdigest()
        now = time.monotonic()
        cutoff = now - 3600.0
        with self._lock:
            dq = self._vote_timestamps[bucket_key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.max_votes_per_hour:
                raise AuthenticationError(
                    "Rate limit exceeded. Please wait a bit before submitting more votes.",
                    429,
                )
            dq.append(now)

    @staticmethod
    def _extract_token(headers: Any) -> str:
        auth = str(headers.get("Authorization", "") or "")
        if auth.lower().startswith("bearer "):
            return auth.split(" ", 1)[1].strip()
        raw_cookie = str(headers.get("Cookie", "") or "")
        if raw_cookie:
            cookie = SimpleCookie()
            cookie.load(raw_cookie)
            if "perla_public_ab" in cookie:
                return cookie["perla_public_ab"].value
        return ""

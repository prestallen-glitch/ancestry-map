#!/usr/bin/env python3
"""Poster purchase entitlements + provider-agnostic checkout (stdlib only).

Privacy model: nothing about a family tree is stored permanently. An entitlement is an
in-memory record keyed to the visitor's existing ephemeral session (`ancestry_session`)
and to a fingerprint of the map it was bought for; it disappears when the session expires,
is cleared, or the server restarts. Short-lived HMAC-signed download tokens can carry an
entitlement across a checkout redirect.

Checkout providers (select with POSTER_CHECKOUT_PROVIDER = none | stripe | paddle; default
auto-detects Stripe/Paddle keys, else "unconfigured"):

  UnconfiguredCheckoutProvider   "Checkout is opening soon" (no money can move)
  StripeCheckoutProvider         STRIPE_SECRET_KEY + STRIPE_PRICE_ID -> Checkout Session (mode=payment);
                                 the return URL is verified server-side (payment_status == "paid")
  PaddleCheckoutProvider         PADDLE_API_KEY + PADDLE_PRICE_ID (+ PADDLE_CLIENT_TOKEN, PADDLE_ENV):
                                 config stub; the transaction/webhook flow is not wired yet

Test unlock: POSTER_PREVIEW_UNLOCK_CODE enables POST /api/poster/unlock with that code;
local (non-hosted) mode always allows a test unlock so the owner can inspect exports.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping

DEFAULT_TTL = 4 * 3600
TOKEN_TTL = 15 * 60


def map_fingerprint(data: Mapping[str, Any] | None) -> str:
    """Stable id of the map a purchase applies to (no names; only ids + source)."""
    if not data:
        return "none"
    meta = data.get("meta") or {}
    ids = sorted(str(p.get("id")) for p in (data.get("people") or []))
    basis = json.dumps([meta.get("sourceName"), meta.get("rootId"), meta.get("dataSource"), ids], sort_keys=True)
    return hashlib.sha256(basis.encode()).hexdigest()[:24]


@dataclass
class Entitlement:
    session_key: str
    map_key: str
    source: str  # "test-unlock" | "local" | "stripe" | "paddle" | "token"
    granted_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    order_ref: str | None = None

    def public(self) -> dict[str, Any]:
        return {"source": self.source, "grantedAt": int(self.granted_at), "expiresAt": int(self.expires_at)}


class PosterEntitlementStore:
    """In-memory, session-scoped entitlements (never written to disk)."""

    def __init__(self, ttl: int = DEFAULT_TTL, secret: bytes | None = None) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._items: dict[str, dict[str, Entitlement]] = {}
        self._attempts: dict[str, list[float]] = {}
        env_secret = os.environ.get("POSTER_TOKEN_SECRET")
        self._secret = secret or (env_secret.encode() if env_secret else secrets.token_bytes(32))

    # ---- entitlements
    def grant(self, session_key: str, map_key: str, source: str, order_ref: str | None = None,
              ttl: int | None = None) -> Entitlement:
        ent = Entitlement(session_key, map_key, source, expires_at=time.time() + (ttl or self.ttl), order_ref=order_ref)
        with self._lock:
            self._items.setdefault(session_key, {})[map_key] = ent
        return ent

    def active(self, session_key: str | None, map_key: str) -> Entitlement | None:
        if not session_key:
            return None
        with self._lock:
            ent = (self._items.get(session_key) or {}).get(map_key)
            if ent and ent.expires_at < time.time():
                self._items[session_key].pop(map_key, None)
                return None
            return ent

    def revoke_session(self, session_key: str) -> None:
        with self._lock:
            self._items.pop(session_key, None)
            self._attempts.pop(session_key, None)

    def sweep(self) -> int:
        now = time.time()
        n = 0
        with self._lock:
            for sk in list(self._items):
                for mk in list(self._items[sk]):
                    if self._items[sk][mk].expires_at < now:
                        self._items[sk].pop(mk)
                        n += 1
                if not self._items[sk]:
                    self._items.pop(sk)
        return n

    def count(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._items.values())

    # ---- brute-force guard for unlock codes
    def allow_attempt(self, session_key: str, limit: int = 8, window: int = 900) -> bool:
        now = time.time()
        with self._lock:
            recent = [t for t in self._attempts.get(session_key, []) if now - t < window]
            if len(recent) >= limit:
                self._attempts[session_key] = recent
                return False
            recent.append(now)
            self._attempts[session_key] = recent
            return True

    # ---- signed short-lived tokens
    def session_ref(self, session_key: str) -> str:
        """Opaque reference to a session that is safe to hand to a payment provider."""
        return hmac.new(self._secret, b"ref:" + session_key.encode(), hashlib.sha256).hexdigest()[:32]

    def issue_token(self, session_key: str, map_key: str, ttl: int = TOKEN_TTL) -> str:
        payload = json.dumps({"s": self.session_ref(session_key), "m": map_key, "e": int(time.time() + ttl)},
                             separators=(",", ":")).encode()
        body = base64.urlsafe_b64encode(payload).rstrip(b"=")
        sig = base64.urlsafe_b64encode(hmac.new(self._secret, body, hashlib.sha256).digest()).rstrip(b"=")
        return (body + b"." + sig).decode()

    def verify_token(self, token: str | None, session_key: str, map_key: str) -> bool:
        if not token or token.count(".") != 1:
            return False
        body, sig = token.encode().split(b".")
        good = base64.urlsafe_b64encode(hmac.new(self._secret, body, hashlib.sha256).digest()).rstrip(b"=")
        if not hmac.compare_digest(sig, good):
            return False
        try:
            payload = json.loads(base64.urlsafe_b64decode(body + b"=" * (-len(body) % 4)))
        except ValueError:
            return False
        return (payload.get("e", 0) >= time.time() and payload.get("m") == map_key
                and hmac.compare_digest(str(payload.get("s")), self.session_ref(session_key)))


# --------------------------------------------------------------------- checkout


class CheckoutError(Exception):
    """A checkout provider failed (message is safe to show; never includes keys)."""


class CheckoutProvider:
    name = "base"
    live = False

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self.env = dict(os.environ if env is None else env)

    @property
    def configured(self) -> bool:
        return False

    def public_config(self) -> dict[str, Any]:
        return {"provider": self.name, "configured": self.configured, "live": self.configured and self.live}

    def create_checkout(self, *, session_ref: str, map_key: str, base_url: str, price_cents: int,
                        description: str) -> dict[str, Any]:
        raise NotImplementedError

    def verify_return(self, params: Mapping[str, str], session_ref: str) -> dict[str, Any] | None:
        """Return {"mapKey", "orderRef"} for a confirmed payment, else None."""
        return None


class UnconfiguredCheckoutProvider(CheckoutProvider):
    name = "unconfigured"

    def create_checkout(self, **_: Any) -> dict[str, Any]:
        return {"ok": False, "status": "coming_soon", "provider": self.name,
                "message": "Checkout is opening soon. Your free preview stays available, and nothing has been charged."}


class StripeCheckoutProvider(CheckoutProvider):
    name = "stripe"
    live = True
    api = "https://api.stripe.com/v1"

    @property
    def configured(self) -> bool:
        return bool(self.env.get("STRIPE_SECRET_KEY") and self.env.get("STRIPE_PRICE_ID"))

    def _call(self, method: str, path: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(self.env.get("STRIPE_API_BASE", self.api) + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.env["STRIPE_SECRET_KEY"])
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise CheckoutError(f"Stripe returned HTTP {exc.code}.") from None
        except (urllib.error.URLError, OSError, ValueError):
            raise CheckoutError("Couldn't reach Stripe. Please try again.") from None

    def create_checkout(self, *, session_ref: str, map_key: str, base_url: str, price_cents: int,
                        description: str) -> dict[str, Any]:
        if not self.configured:
            raise CheckoutError("Stripe checkout isn't configured.")
        res = self._call("POST", "/checkout/sessions", {
            "mode": "payment",
            "line_items[0][price]": self.env["STRIPE_PRICE_ID"],
            "line_items[0][quantity]": "1",
            "client_reference_id": session_ref,
            "metadata[map_key]": map_key,
            "metadata[product]": "poster",
            "success_url": base_url + "/api/poster/checkout/return?provider=stripe&cs={CHECKOUT_SESSION_ID}",
            "cancel_url": base_url + "/?poster=cancelled",
        })
        if not res.get("url"):
            raise CheckoutError("Stripe didn't return a checkout URL.")
        return {"ok": True, "status": "redirect", "provider": self.name, "url": res["url"]}

    def verify_return(self, params: Mapping[str, str], session_ref: str) -> dict[str, Any] | None:
        cs = params.get("cs") or ""
        if not cs.startswith("cs_") or len(cs) > 200:
            return None
        res = self._call("GET", "/checkout/sessions/" + urllib.parse.quote(cs, safe=""))
        if res.get("payment_status") != "paid" or res.get("client_reference_id") != session_ref:
            return None
        return {"mapKey": (res.get("metadata") or {}).get("map_key"), "orderRef": res.get("id")}


class PaddleCheckoutProvider(CheckoutProvider):
    name = "paddle"
    live = False  # stub until the Paddle transaction + webhook flow is implemented

    @property
    def configured(self) -> bool:
        return bool(self.env.get("PADDLE_API_KEY") and self.env.get("PADDLE_PRICE_ID"))

    def public_config(self) -> dict[str, Any]:
        out = super().public_config()
        out["environment"] = "sandbox" if (self.env.get("PADDLE_ENV") or "").lower() == "sandbox" else "production"
        if self.env.get("PADDLE_CLIENT_TOKEN"):
            out["clientToken"] = self.env["PADDLE_CLIENT_TOKEN"]  # Paddle.js client tokens are public by design
            out["priceId"] = self.env.get("PADDLE_PRICE_ID")
        return out

    def create_checkout(self, **_: Any) -> dict[str, Any]:
        return {"ok": False, "status": "coming_soon", "provider": self.name,
                "message": "Checkout is opening soon (Paddle setup in progress). Nothing has been charged."}


PROVIDERS = {"none": UnconfiguredCheckoutProvider, "unconfigured": UnconfiguredCheckoutProvider,
             "stripe": StripeCheckoutProvider, "paddle": PaddleCheckoutProvider}


def checkout_provider_from_env(env: Mapping[str, str] | None = None) -> CheckoutProvider:
    env = dict(os.environ if env is None else env)
    choice = (env.get("POSTER_CHECKOUT_PROVIDER") or "auto").strip().lower()
    if choice == "auto":
        if env.get("STRIPE_SECRET_KEY") and env.get("STRIPE_PRICE_ID"):
            choice = "stripe"
        elif env.get("PADDLE_API_KEY") and env.get("PADDLE_PRICE_ID"):
            choice = "paddle"
        else:
            choice = "none"
    cls = PROVIDERS.get(choice, UnconfiguredCheckoutProvider)
    provider = cls(env)
    if not provider.configured and cls is not UnconfiguredCheckoutProvider:
        return UnconfiguredCheckoutProvider(env)
    return provider


def unlock_code(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return (env.get("POSTER_PREVIEW_UNLOCK_CODE") or "").strip()


def check_unlock_code(given: Any, expected: str) -> bool:
    if not expected:
        return False
    return hmac.compare_digest(str(given or "").strip().encode(), expected.encode())

"""A software authenticator for the tests: what a platform passkey does, minus the hardware.

It consumes exactly the JSON our /webauthn endpoints return (the browser `PublicKeyCredential*OptionsJSON` shape,
base64url everywhere) and produces exactly what `passkeys.js` posts back, so the tests cover the wire format.
ES256 only, attestation "none", one credential per instance. Built on cryptography + cbor2, which py_webauthn
already pulls in (the `soft-webauthn` package pins a fido2 that cannot coexist with py_webauthn 3).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

UP, UV, BE, BS, AT = 0x01, 0x04, 0x08, 0x10, 0x40


class InvalidStateError(Exception):
    """What the browser raises when excludeCredentials names a credential this authenticator already has."""


class NotAllowedError(Exception):
    """What the browser raises when no allowed credential is available (or the user cancels)."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class SoftAuthenticator:
    def __init__(self, *, uv: bool = False, counter: bool = True, backed_up: bool = False):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(32)
        self.sign_count = 0
        self.uv = uv
        self.counter = counter  # synced passkeys (iCloud, Google) report 0 forever
        self.backed_up = backed_up
        self.user_handle: bytes | None = None

    @property
    def id(self) -> str:
        return b64u(self.credential_id)

    def _cose_key(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _flags(self, attested: bool) -> int:
        flags = UP | (UV if self.uv else 0) | (BE | BS if self.backed_up else 0)
        return flags | AT if attested else flags

    @staticmethod
    def _client_data(kind: str, challenge: str, origin: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def create(self, options: dict, origin: str) -> dict:
        """navigator.credentials.create({publicKey: options}) followed by credential.toJSON()."""
        assert any(p["alg"] == -7 for p in options["pubKeyCredParams"]), "server must accept ES256"
        if any(unb64u(x["id"]) == self.credential_id for x in options.get("excludeCredentials") or []):
            raise InvalidStateError("credential already registered")
        self.user_handle = unb64u(options["user"]["id"])
        client_data = self._client_data("webauthn.create", options["challenge"], origin)
        auth_data = (
            hashlib.sha256(options["rp"]["id"].encode()).digest()
            + bytes([self._flags(attested=True)])
            + struct.pack(">I", 0)
            + bytes(16)  # aaguid
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self._cose_key()
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": self.id,
            "rawId": self.id,
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "clientExtensionResults": {},
            "response": {
                "clientDataJSON": b64u(client_data),
                "attestationObject": b64u(attestation),
                "transports": ["internal"],
            },
        }

    def get(self, options: dict, origin: str, *, sign_count: int | None = None, challenge: str | None = None) -> dict:
        """navigator.credentials.get({publicKey: options}) followed by credential.toJSON().
        `sign_count` forces a counter value (to replay a stale one); `challenge` substitutes another challenge."""
        allow = options.get("allowCredentials") or []
        if allow and not any(unb64u(x["id"]) == self.credential_id for x in allow):
            raise NotAllowedError("no allowed credential here")
        if sign_count is None:
            if self.counter:
                self.sign_count += 1
            sign_count = self.sign_count
        client_data = self._client_data("webauthn.get", challenge or options["challenge"], origin)
        auth_data = (
            hashlib.sha256(options["rpId"].encode()).digest()
            + bytes([self._flags(attested=False)])
            + struct.pack(">I", sign_count)
        )
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        response = {
            "clientDataJSON": b64u(client_data),
            "authenticatorData": b64u(auth_data),
            "signature": b64u(signature),
        }
        if self.user_handle is not None:
            response["userHandle"] = b64u(self.user_handle)
        return {
            "id": self.id,
            "rawId": self.id,
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "clientExtensionResults": {},
            "response": response,
        }

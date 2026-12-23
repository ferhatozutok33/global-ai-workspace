"""Fail-closed Named Pipe client for V4ApprovalBroker; reuses core.win_crypto (zero crypto rewrites)."""
from __future__ import annotations

import hashlib
import os
import struct
import time
from pathlib import Path
from typing import Any, Callable

from .win_crypto import CryptoError, bcrypt_verify_p256_signature

DEFAULT_PIPE_NAME = r"\\.\pipe\V4ApprovalBroker"
DEFAULT_PIN_PATH = Path(r"C:\ProgramData\V4ApprovalBroker\broker_pubkey.pin")
MAX_FRAME_LEN = 16384
MAX_TTL_SEC = 60


class BrokerError(RuntimeError):
    """Raised on any broker IPC failure, bad signature, pin mismatch, or timeout (fail-closed)."""


def _parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def send_broker_command(
    fields: dict[str, str],
    *,
    pipe_name: str = DEFAULT_PIPE_NAME,
    timeout_sec: float = 5.0,
) -> dict[str, str]:
    """Send one length-prefixed request over the protected Named Pipe and parse key=value response."""
    if os.name != "nt":
        raise BrokerError("broker_unavailable_non_windows")
    lines: list[str] = []
    for k, v in fields.items():
        ks, vs = str(k), str(v)
        if not ks or any(ch in ks for ch in ("\r", "\n", "\x00", "=")):
            raise BrokerError("invalid_key_character")
        if any(ch in vs for ch in ("\r", "\n", "\x00")):
            raise BrokerError("invalid_value_character")
        lines.append(f"{ks}={vs}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    if not (1 <= len(payload) <= MAX_FRAME_LEN):
        raise BrokerError("invalid_frame_size")
    deadline = time.monotonic() + max(0.2, timeout_sec)
    while True:
        try:
            with open(pipe_name, "r+b", buffering=0) as fh:
                fh.write(struct.pack("<I", len(payload)) + payload)
                hdr = fh.read(4)
                if len(hdr) != 4:
                    raise BrokerError("broker_truncated_header")
                rlen = struct.unpack("<I", hdr)[0]
                if not (1 <= rlen <= MAX_FRAME_LEN):
                    raise BrokerError("broker_invalid_response_len")
                body = b""
                while len(body) < rlen:
                    chunk = fh.read(rlen - len(body))
                    if not chunk:
                        raise BrokerError("broker_truncated_body")
                    body += chunk
            return _parse_kv(body.decode("utf-8"))
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise BrokerError(f"broker_unreachable:{type(exc).__name__}") from exc
            time.sleep(0.05)


def load_pinned_broker_key(pin_path: Path = DEFAULT_PIN_PATH) -> tuple[bytes, bytes, str]:
    """Load pinned 64-byte ECDSA P-256 public key (x||y) and its SHA-256 broker_key_id."""
    try:
        raw = pin_path.read_text(encoding="utf-8").strip()
        pub64 = bytes.fromhex(raw)
    except (OSError, ValueError) as exc:
        raise BrokerError("broker_pin_unreadable") from exc
    if len(pub64) != 64:
        raise BrokerError("broker_pin_invalid_length")
    return pub64[:32], pub64[32:], hashlib.sha256(pub64).hexdigest()


def verify_broker_signed_grant(
    grant: dict[str, Any],
    expected_action: str,
    expected_scope: str | None,
    *,
    pin_path: Path = DEFAULT_PIN_PATH,
    pipe_name: str = DEFAULT_PIPE_NAME,
    consume_on_broker: bool = True,
) -> bool:
    """Verify broker ECDSA P-256 signature via core.win_crypto and optionally consume atomically on broker."""
    try:
        px, py, pinned_kid = load_pinned_broker_key(pin_path)
        gid = str(grant["grant_id"])
        act = str(grant["action"])
        scope = str(grant["scope"])
        diff = str(grant["diff_sha256"])
        csid = str(grant["client_sid"])
        iat = int(grant["issued_at"])
        exp = int(grant["expires_at"])
        kid = str(grant["broker_key_id"])
        bsig = bytes.fromhex(str(grant["broker_sig"]))
        if kid != pinned_kid or act != expected_action:
            return False
        if expected_scope is not None and scope != expected_scope:
            return False
        now = int(time.time())
        if exp <= now or (exp - iat) > MAX_TTL_SEC or (exp - now) > MAX_TTL_SEC:
            return False
        canon = f"v4ap-grant-1|{gid}|{act}|{scope}|{diff}|{csid}|{iat}|{exp}|{kid}".encode("utf-8")
        digest = hashlib.sha256(canon).digest()
        # Reuses existing Stage 28.6 native CNG verifier directly (zero crypto rewrite).
        if not bcrypt_verify_p256_signature(px, py, digest, bsig):
            return False
        if consume_on_broker:
            resp = send_broker_command(
                {
                    "cmd": "CONSUME_GRANT",
                    "grant_id": gid,
                    "action": act,
                    "scope": scope,
                    "diff_sha256": diff,
                    "client_sid": csid,
                    "issued_at": str(iat),
                    "expires_at": str(exp),
                    "broker_key_id": kid,
                    "broker_sig": bsig.hex(),
                },
                pipe_name=pipe_name,
            )
            return resp.get("ok") == "1" and resp.get("status") == "CONSUMED"
        return True
    except (KeyError, ValueError, TypeError, BrokerError, CryptoError):
        return False


def make_broker_provenance_verifier(
    pin_path: Path = DEFAULT_PIN_PATH,
    *,
    pipe_name: str = DEFAULT_PIPE_NAME,
    consume_on_broker: bool = True,
) -> Callable[[dict[str, Any], str, str | None], bool]:
    """Build a fail-closed provenance_verifier callback for evaluate_decision_gate()."""

    def _verify(grant: dict[str, Any], action: str, scope: str | None) -> bool:
        return verify_broker_signed_grant(
            grant, action, scope,
            pin_path=pin_path, pipe_name=pipe_name, consume_on_broker=consume_on_broker,
        )

    return _verify

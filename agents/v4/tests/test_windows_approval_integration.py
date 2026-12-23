"""Integration tests for V4ApprovalBroker Named Pipe IPC, approval_client, and win_hello_helper.

NOTE: --pipe-test runs non-elevated in user mode with an ephemeral CNG key strictly for offline IPC/protocol proof.
Real NT SERVICE\\V4ApprovalBroker Service SID, ACL isolation, TPM key, and interactive Windows Hello UP+UV
remain BLOCKED until user approves elevation and enrollment.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from core import approval_client as ac
from core import win_crypto as wc
from core import win_hello_helper as wh
from core.routing import ApprovalGrantLedger, evaluate_decision_gate

WT_ROOT = Path(__file__).resolve().parent.parent
INSTALLED_BROKER_EXE = Path(r"C:\Program Files\V4ApprovalBroker\v4_approval_broker.exe")
BROKER_EXE = (
    WT_ROOT / "broker" / "v4_approval_broker.exe"
    if (WT_ROOT / "broker" / "v4_approval_broker.exe").exists()
    else INSTALLED_BROKER_EXE
)


def _cng_make_ephemeral_signer() -> tuple[bytes, object]:
    """Create a test-only ephemeral P-256 CNG keypair and return (pub64, sign_fn)."""
    dll = ctypes.WinDLL("bcrypt.dll")
    dll.BCryptOpenAlgorithmProvider.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.LPCWSTR, wt.ULONG]
    dll.BCryptOpenAlgorithmProvider.restype = wt.LONG
    dll.BCryptGenerateKeyPair.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wt.ULONG, wt.ULONG]
    dll.BCryptGenerateKeyPair.restype = wt.LONG
    dll.BCryptFinalizeKeyPair.argtypes = [ctypes.c_void_p, wt.ULONG]
    dll.BCryptFinalizeKeyPair.restype = wt.LONG
    dll.BCryptExportKey.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG), wt.ULONG]
    dll.BCryptExportKey.restype = wt.LONG
    dll.BCryptSignHash.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.ULONG, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG), wt.ULONG]
    dll.BCryptSignHash.restype = wt.LONG
    dll.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
    dll.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wt.ULONG]

    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    assert dll.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), "ECDSA_P256", None, 0) == 0
    assert dll.BCryptGenerateKeyPair(h_alg, ctypes.byref(h_key), 256, 0) == 0
    assert dll.BCryptFinalizeKeyPair(h_key, 0) == 0
    cb = wt.ULONG(0)
    assert dll.BCryptExportKey(h_key, None, "ECCPUBLICBLOB", None, 0, ctypes.byref(cb), 0) == 0
    pub = ctypes.create_string_buffer(cb.value)
    assert dll.BCryptExportKey(h_key, None, "ECCPUBLICBLOB", pub, cb.value, ctypes.byref(cb), 0) == 0

    def _sign(digest32: bytes) -> bytes:
        scb = wt.ULONG(0)
        db = ctypes.create_string_buffer(digest32, 32)
        assert dll.BCryptSignHash(h_key, None, db, 32, None, 0, ctypes.byref(scb), 0) == 0
        sb = ctypes.create_string_buffer(scb.value)
        assert dll.BCryptSignHash(h_key, None, db, 32, sb, scb.value, ctypes.byref(scb), 0) == 0
        return sb.raw[:scb.value]

    return pub.raw[8:72], _sign


def test_read_only_windows_hello_and_ksp_readiness():
    if os.name != "nt":
        pytest.skip("Windows-only WebAuthn/NCrypt readiness probe")
    info = wh.check_hello_readiness()
    assert info["ok"] is True
    assert info["webauthn_api_version"] >= 1
    assert info["platform_authenticator_available"] is True
    assert info["passport_ksp"] == "0x00000000"
    assert info["tpm_platform_ksp"] == "0x00000000"
    # Enrollment MUST refuse without explicit user opt-in.
    with pytest.raises(PermissionError, match="Explicit user approval required"):
        wh.enroll_non_exportable_p256_key("V4TestKey", confirm_user_enrollment=False)


def test_offline_named_pipe_broker_e2e_and_attacks(tmp_path: Path):
    if os.name != "nt" or not BROKER_EXE.exists():
        pytest.skip(f"Compiled Windows broker binary unavailable: {BROKER_EXE}")
    pipe_name = rf"\\.\pipe\V4ApprovalBrokerTest_{uuid.uuid4().hex[:12]}"
    proc = subprocess.Popen([str(BROKER_EXE), "--pipe-test", pipe_name, "16"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        ping = ac.send_broker_command({"cmd": "PING"}, pipe_name=pipe_name, timeout_sec=5.0)
        assert ping["ok"] == "1" and ping["test_mode"] == "1" and ping["tpm_backed"] == "0"
        pin_file = tmp_path / "broker_pubkey.pin"
        pin_file.write_text(ping["broker_pub"], encoding="utf-8")

        # Register ephemeral user pubkey (test-mode only!)
        user_pub, user_sign = _cng_make_ephemeral_signer()
        reg = ac.send_broker_command({"cmd": "TEST_REGISTER_USER_PUB", "user_pub": user_pub.hex()}, pipe_name=pipe_name)
        assert reg["ok"] == "1"

        diff_hex = hashlib.sha256(b"diff-content").hexdigest()
        chal = ac.send_broker_command(
            {"cmd": "ISSUE_CHALLENGE", "action": "git_push", "scope": "repo:v4", "diff_sha256": diff_hex},
            pipe_name=pipe_name,
        )
        assert chal["ok"] == "1"
        digest = bytes.fromhex(chal["prompt_digest"])

        # Bad signature burns challenge (single-use)
        bad_sig = bytes([user_sign(digest)[0] ^ 0xFF]) + user_sign(digest)[1:]
        mint_bad = ac.send_broker_command(
            {"cmd": "MINT_GRANT", "challenge_id": chal["challenge_id"], "user_sig": bad_sig.hex()},
            pipe_name=pipe_name,
        )
        assert mint_bad["ok"] == "0" and mint_bad["error"] == "invalid_user_assertion"
        reuse = ac.send_broker_command(
            {"cmd": "MINT_GRANT", "challenge_id": chal["challenge_id"], "user_sig": user_sign(digest).hex()},
            pipe_name=pipe_name,
        )
        assert reuse["ok"] == "0" and reuse["error"] == "challenge_invalid_or_expired"

        # Fresh valid challenge -> mint -> verify via core.approval_client -> consume once -> replay blocked
        chal2 = ac.send_broker_command(
            {"cmd": "ISSUE_CHALLENGE", "action": "git_push", "scope": "repo:v4", "diff_sha256": diff_hex},
            pipe_name=pipe_name,
        )
        mint_ok = ac.send_broker_command(
            {"cmd": "MINT_GRANT", "challenge_id": chal2["challenge_id"], "user_sig": user_sign(bytes.fromhex(chal2["prompt_digest"])).hex()},
            pipe_name=pipe_name,
        )
        assert mint_ok["ok"] == "1"

        grant = {
            "grant_id": mint_ok["grant_id"],
            "action": mint_ok["action"],
            "scope": mint_ok["scope"],
            "diff_sha256": mint_ok["diff_sha256"],
            "client_sid": mint_ok["client_sid"],
            "issued_by": "user",
            "source": "explicit_user",
            "issued_at": int(mint_ok["issued_at"]),
            "expires_at": int(mint_ok["expires_at"]),
            "broker_key_id": mint_ok["broker_key_id"],
            "broker_sig": mint_ok["broker_sig"],
        }

        # Tampered broker signature rejected without consuming
        bad_grant = {**grant, "broker_sig": bytes.fromhex(grant["broker_sig"]).hex().replace("a", "b", 1)}
        if bad_grant["broker_sig"] == grant["broker_sig"]:
            bad_grant["broker_sig"] = ("00" if not grant["broker_sig"].startswith("00") else "ff") + grant["broker_sig"][2:]
        assert ac.verify_broker_signed_grant(bad_grant, "git_push", "repo:v4", pin_path=pin_file, pipe_name=pipe_name) is False

        # Public-key substitution (tampered pin file) rejected
        fake_pin = tmp_path / "fake.pin"
        fake_pin.write_text(("11" * 64), encoding="utf-8")
        assert ac.verify_broker_signed_grant(grant, "git_push", "repo:v4", pin_path=fake_pin, pipe_name=pipe_name) is False

        # Action/scope mismatch rejected
        assert ac.verify_broker_signed_grant(grant, "git_merge", "repo:v4", pin_path=pin_file, pipe_name=pipe_name) is False
        assert ac.verify_broker_signed_grant(grant, "git_push", "repo:other", pin_path=pin_file, pipe_name=pipe_name) is False

        # Missing pin file fails closed
        assert ac.verify_broker_signed_grant(grant, "git_push", "repo:v4", pin_path=tmp_path / "absent.pin", pipe_name=pipe_name) is False

        # Valid grant succeeds through evaluate_decision_gate + broker atomic consume, replay fails
        ledger = ApprovalGrantLedger(tmp_path / "v4_ledger.json")
        verifier = ac.make_broker_provenance_verifier(pin_file, pipe_name=pipe_name, consume_on_broker=True)
        r1 = evaluate_decision_gate(
            "git_push", actor_role="supervisor", approval_grant=grant,
            expected_scope="repo:v4", grant_ledger=ledger, provenance_verifier=verifier,
        )
        assert r1["allowed"] is True
        r2 = evaluate_decision_gate(
            "git_push", actor_role="supervisor", approval_grant=grant,
            expected_scope="repo:v4", grant_ledger=ledger, provenance_verifier=verifier,
        )
        assert r2["allowed"] is False

        # Forged plain grant (no broker sig) rejected
        forged = {
            "grant_id": "forged-plain",
            "action": "git_push",
            "scope": "repo:v4",
            "issued_by": "user",
            "source": "explicit_user",
            "expires_at": int(time.time()) + 60,
        }
        r_forged = evaluate_decision_gate(
            "git_push", actor_role="worker", approval_grant=forged,
            expected_scope="repo:v4", grant_ledger=ledger, provenance_verifier=verifier,
        )
        assert r_forged["allowed"] is False and r_forged["reason"] == "invalid_user_provenance_signature"

        # Disallowed action rejected at broker boundary
        bad_act = ac.send_broker_command(
            {"cmd": "ISSUE_CHALLENGE", "action": "drop_prod", "scope": "x", "diff_sha256": diff_hex},
            pipe_name=pipe_name,
        )
        assert bad_act["ok"] == "0" and bad_act["error"] == "invalid_request"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_broker_unreachable_fails_closed(tmp_path: Path):
    pin_file = tmp_path / "p.pin"
    pin_file.write_text("22" * 64, encoding="utf-8")
    v = ac.make_broker_provenance_verifier(pin_file, pipe_name=rf"\\.\pipe\Missing_{uuid.uuid4().hex}")
    assert v({}, "git_push", "repo:v4") is False
    # Control-character / delimiter injection rejected before pipe I/O
    with pytest.raises(ac.BrokerError, match="invalid_value_character"):
        ac.send_broker_command({"cmd": "PING", "scope": "ok\ncmd=MINT_GRANT"}, pipe_name=rf"\\.\pipe\Missing_{uuid.uuid4().hex}")
    with pytest.raises(ac.BrokerError, match="invalid_key_character"):
        ac.send_broker_command({"cmd=x": "PING"}, pipe_name=rf"\\.\pipe\Missing_{uuid.uuid4().hex}")

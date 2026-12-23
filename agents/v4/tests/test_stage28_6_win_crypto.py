"""Stage 28.6 tests: Native Windows CNG BCrypt, deterministic synthetic ECDSA P-256 vectors, WebAuthn parser, and Stage 28.5 gate integration."""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import struct
import time
from pathlib import Path

import pytest

from core import win_crypto as wc
from core.kanban import file_lock
from core.routing import ApprovalGrantLedger, MAX_GRANT_TTL_SEC, evaluate_decision_gate
from core.skills_loop import SkillImprovementPipeline

# ---------------------------------------------------------------------------
# Pure-Python deterministic NIST P-256 test vector generator (test-only!)
# ---------------------------------------------------------------------------
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_N = wc.P256_ORDER
_DET_PRIV_D = 0x112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF


def _pt_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + _A) * pow(2 * y1, _P - 2, _P) % _P
    else:
        lam = (y2 - y1) * pow(x2 - x1, _P - 2, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return (x3, y3)


def _pt_mul(k: int, p):
    r = None
    add = p
    while k:
        if k & 1:
            r = _pt_add(r, add)
        add = _pt_add(add, add)
        k >>= 1
    return r


def _det_pub_xy(d: int = _DET_PRIV_D) -> tuple[bytes, bytes]:
    x, y = _pt_mul(d, (_GX, _GY))
    return x.to_bytes(32, "big"), y.to_bytes(32, "big")


def _det_sign_p1363(digest: bytes, d: int = _DET_PRIV_D) -> bytes:
    z = int.from_bytes(digest, "big")
    k = (int.from_bytes(hashlib.sha256(d.to_bytes(32, "big") + digest).digest(), "big") % (_N - 1)) + 1
    rx, _ = _pt_mul(k, (_GX, _GY))
    r = rx % _N
    s = (pow(k, _N - 2, _N) * (z + r * d)) % _N
    if s > _N // 2:
        s = _N - s
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _der_int(val: int) -> bytes:
    b = val.to_bytes((val.bit_length() + 7) // 8 or 1, "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return b"\x02" + bytes([len(b)]) + b


def _p1363_to_der(sig64: bytes) -> bytes:
    r = int.from_bytes(sig64[:32], "big")
    s = int.from_bytes(sig64[32:], "big")
    body = _der_int(r) + _der_int(s)
    return b"\x30" + bytes([len(body)]) + body


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_auth_data(rp_id: str, *, up: bool = True, uv: bool = True, sign_count: int = 0, cred_id: bytes | None = None) -> bytes:
    flags = (0x01 if up else 0) | (0x04 if uv else 0) | (0x40 if cred_id is not None else 0)
    buf = hashlib.sha256(rp_id.encode("utf-8")).digest() + bytes([flags]) + struct.pack(">I", sign_count)
    if cred_id is not None:
        buf += b"\xAA" * 16 + struct.pack(">H", len(cred_id)) + cred_id
    return buf


def _make_client_data(challenge: bytes, *, ctype: str = "webauthn.get", origin: str = "https://v4.local", cross_origin: bool | None = False) -> bytes:
    obj: dict = {"type": ctype, "challenge": _b64u(challenge), "origin": origin}
    if cross_origin is not None:
        obj["crossOrigin"] = cross_origin
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------------
# 1. REAL NATIVE WINDOWS CNG API TESTS (bcrypt.dll)
# ---------------------------------------------------------------------------
def _cng_generate_and_sign(digest: bytes) -> tuple[bytes, bytes, bytes]:
    """Generate an ephemeral P-256 keypair and sign digest using native Windows bcrypt.dll (test-only)."""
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
    try:
        assert dll.BCryptGenerateKeyPair(h_alg, ctypes.byref(h_key), 256, 0) == 0
        assert dll.BCryptFinalizeKeyPair(h_key, 0) == 0
        cb = wt.ULONG(0)
        assert dll.BCryptExportKey(h_key, None, "ECCPUBLICBLOB", None, 0, ctypes.byref(cb), 0) == 0
        pub = ctypes.create_string_buffer(cb.value)
        assert dll.BCryptExportKey(h_key, None, "ECCPUBLICBLOB", pub, cb.value, ctypes.byref(cb), 0) == 0
        sig_cb = wt.ULONG(0)
        dig_buf = ctypes.create_string_buffer(digest, 32)
        assert dll.BCryptSignHash(h_key, None, dig_buf, 32, None, 0, ctypes.byref(sig_cb), 0) == 0
        sig_buf = ctypes.create_string_buffer(sig_cb.value)
        assert dll.BCryptSignHash(h_key, None, dig_buf, 32, sig_buf, sig_cb.value, ctypes.byref(sig_cb), 0) == 0
        sig_raw = sig_buf.raw[:sig_cb.value]
        r_i = int.from_bytes(sig_raw[:32], "big")
        s_i = int.from_bytes(sig_raw[32:], "big")
        if s_i > wc.P256_HALF_ORDER:
            s_i = wc.P256_ORDER - s_i
        sig_low = r_i.to_bytes(32, "big") + s_i.to_bytes(32, "big")
        return pub.raw[8:40], pub.raw[40:72], sig_low
    finally:
        if h_key.value:
            dll.BCryptDestroyKey(h_key)
        if h_alg.value:
            dll.BCryptCloseAlgorithmProvider(h_alg, 0)


def test_native_cng_bcrypt_rng_and_roundtrip():
    assert wc.bcrypt_available() is True
    r1 = wc.bcrypt_gen_random(32)
    r2 = wc.bcrypt_gen_random(32)
    assert len(r1) == 32 and len(r2) == 32 and r1 != r2
    for bad in (0, -1, True, wc.MAX_RNG_BYTES + 1):
        with pytest.raises(wc.CryptoError):
            wc.bcrypt_gen_random(bad)

    chal = wc.bcrypt_gen_random(32)
    cred_id = wc.bcrypt_gen_random(16)
    auth_data = _make_auth_data("v4.local", up=True, uv=True, sign_count=0, cred_id=cred_id)
    client_data = _make_client_data(chal)
    digest = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()
    px, py, sig64 = _cng_generate_and_sign(digest)

    res_raw = wc.verify_webauthn_assertion(
        authenticator_data=auth_data, client_data_json=client_data,
        expected_rp_id="v4.local", expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id,
        signature_p1363=sig64, authenticator_type="windows_hello",
    )
    assert res_raw.valid is True and res_raw.reason == "verified"

    res_der = wc.verify_webauthn_assertion(
        authenticator_data=auth_data, client_data_json=client_data,
        expected_rp_id="v4.local", expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id,
        signature_der=_p1363_to_der(sig64), authenticator_type="windows_hello",
    )
    assert res_der.valid is True and res_der.signed_digest_hex == digest.hex()


# ---------------------------------------------------------------------------
# 2. DETERMINISTIC SYNTHETIC ECDSA P-256 VECTORS & ATTACK TESTS
# ---------------------------------------------------------------------------
def test_synthetic_deterministic_vector_and_sign_count_policies():
    px, py = _det_pub_xy()
    chal = bytes.fromhex("00" * 16 + "ff" * 16)
    cred_id = bytes.fromhex("deadbeef01020304")
    client_data = _make_client_data(chal)

    # Windows Hello allows constant signCount=0 and 5->0 reset, rejects 5->4 regression.
    for prev_sc, cur_sc, expect_ok, expect_reason in (
        (0, 0, True, "verified"),
        (5, 0, True, "verified"),
        (5, 6, True, "verified"),
        (5, 4, False, "windows_hello_sign_count_regression"),
    ):
        ad = _make_auth_data("v4.local", up=True, uv=True, sign_count=cur_sc, cred_id=cred_id)
        dig = hashlib.sha256(ad + hashlib.sha256(client_data).digest()).digest()
        sig_der = _p1363_to_der(_det_sign_p1363(dig))
        res = wc.verify_webauthn_assertion(
            authenticator_data=ad, client_data_json=client_data,
            expected_rp_id="v4.local", expected_origin="https://v4.local", expected_challenge=chal,
            public_key_x=px, public_key_y=py, expected_credential_id=cred_id,
            signature_der=sig_der, authenticator_type="windows_hello", previous_sign_count=prev_sc,
        )
        assert res.valid is expect_ok and res.reason == expect_reason

    # Roaming FIDO2 rejects signCount=0, equal, or decreased; accepts strictly greater.
    for prev_sc, cur_sc, expect_ok, expect_reason in (
        (0, 0, False, "roaming_sign_count_invalid"),
        (5, 5, False, "roaming_sign_count_invalid"),
        (5, 4, False, "roaming_sign_count_invalid"),
        (5, 6, True, "verified"),
    ):
        ad = _make_auth_data("v4.local", up=True, uv=True, sign_count=cur_sc, cred_id=cred_id)
        dig = hashlib.sha256(ad + hashlib.sha256(client_data).digest()).digest()
        sig_der = _p1363_to_der(_det_sign_p1363(dig))
        res = wc.verify_webauthn_assertion(
            authenticator_data=ad, client_data_json=client_data,
            expected_rp_id="v4.local", expected_origin="https://v4.local", expected_challenge=chal,
            public_key_x=px, public_key_y=py, expected_credential_id=cred_id,
            signature_der=sig_der, authenticator_type="roaming_fido2", previous_sign_count=prev_sc,
        )
        assert res.valid is expect_ok and res.reason == expect_reason


def test_synthetic_webauthn_attack_vectors():
    px, py = _det_pub_xy()
    chal = bytes.fromhex("a1" * 32)
    cred_id = bytes.fromhex("cafebabe")
    ad = _make_auth_data("v4.local", up=True, uv=True, sign_count=1, cred_id=cred_id)
    cd = _make_client_data(chal)
    dig = hashlib.sha256(ad + hashlib.sha256(cd).digest()).digest()
    sig64 = _det_sign_p1363(dig)
    bad_sig64 = bytes([sig64[0] ^ 0xFF]) + sig64[1:]

    # Invalid signature
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=bad_sig64,
    )
    assert r.valid is False and r.reason == "invalid_signature"

    # Tampered challenge
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=bytes.fromhex("b2" * 32),
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "challenge_mismatch"

    # Wrong RP ID
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd, expected_rp_id="evil.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "rp_id_hash_mismatch"

    # Wrong origin & crossOrigin=True
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://evil.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "origin_mismatch"

    cd_cross = _make_client_data(chal, cross_origin=True)
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd_cross, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "cross_origin_rejected"

    # UV=0 and UP=0
    ad_nouv = _make_auth_data("v4.local", up=True, uv=False, cred_id=cred_id)
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad_nouv, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "user_verification_missing"

    ad_noup = _make_auth_data("v4.local", up=False, uv=True, cred_id=cred_id)
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad_noup, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "user_presence_missing"

    # Credential ID mismatch / missing
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=b"\x01\x02", signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "attested_credential_id_mismatch"

    ad_nocred = _make_auth_data("v4.local", up=True, uv=True, cred_id=None)
    r = wc.verify_webauthn_assertion(
        authenticator_data=ad_nocred, client_data_json=cd, expected_rp_id="v4.local",
        expected_origin="https://v4.local", expected_challenge=chal,
        public_key_x=px, public_key_y=py, expected_credential_id=cred_id, signature_p1363=sig64,
    )
    assert r.valid is False and r.reason == "credential_id_missing"


def test_malformed_der_and_client_data_json_and_auth_data():
    for bad_der in (
        b"",
        b"\x31\x06\x02\x01\x01\x02\x01\x01",          # wrong tag
        b"\x30\x06\x02\x01\x01\x02\x01\x01\x00",      # trailing byte
        b"\x30\x80\x02\x01\x01\x02\x01\x01",          # indefinite length
        b"\x30\x07\x02\x02\x00\x01\x02\x01\x01",      # non-canonical int padding
        b"\x30\x06\x02\x01\x80\x02\x01\x01",          # negative int
        b"\x30\x06\x02\x01\x00\x02\x01\x01",          # r == 0
    ):
        with pytest.raises(wc.CryptoError):
            wc.ecdsa_der_to_p1363(bad_der)

    for bad_json in (
        b"{not json}",
        b'{"type":"webauthn.get","type":"webauthn.get","challenge":"AA","origin":"https://v4.local"}',
        b'{"type":"webauthn.get","challenge":"AA","origin":"https://v4.local","x":NaN}',
        b'{"type":"webauthn.get","challenge":"AA","origin":"https://v4.local","crossOrigin":"no"}',
        b"\xff\xfe",
        b"[]",
    ):
        with pytest.raises(wc.CryptoError):
            wc.parse_client_data_json(bad_json)

    with pytest.raises(wc.CryptoError):
        wc.parse_authenticator_data(b"\x00" * 36)
    with pytest.raises(wc.CryptoError):
        wc.parse_authenticator_data(b"\x00" * 32 + b"\x40" + b"\x00" * 4 + b"\x00" * 5)


def test_fail_closed_when_windows_api_unavailable(monkeypatch):
    monkeypatch.setattr(wc.os, "name", "posix")
    assert wc.bcrypt_available() is False
    with pytest.raises(wc.CryptoError, match="native_cng_unavailable_non_windows"):
        wc.bcrypt_gen_random(16)
    px, py = _det_pub_xy()
    with pytest.raises(wc.CryptoError, match="native_cng_unavailable_non_windows"):
        wc.bcrypt_verify_p256_signature(px, py, b"\x00" * 32, b"\x01" * 64)


# ---------------------------------------------------------------------------
# 3. STAGE 28.5 DECISION GATE, TTL=60s, AND SHARED LOCK INTEGRATION
# ---------------------------------------------------------------------------
def test_stage28_5_ttl_60s_and_fail_closed_verifier(tmp_path: Path):
    now = 1_700_000_000.0
    ledger = ApprovalGrantLedger(tmp_path / "ledger.json")
    assert MAX_GRANT_TTL_SEC == 60.0

    # TTL > 60s rejected
    g_long = {
        "grant_id": "g-long-61",
        "action": "git_push",
        "scope": "repo:v4",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": now + 61.0,
    }
    r_long = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_long,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=lambda *_: True,
    )
    assert r_long["allowed"] is False and r_long["reason"] == "grant_ttl_too_long"

    # Expired grant rejected
    g_exp = {**g_long, "grant_id": "g-exp", "expires_at": now}
    r_exp = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_exp,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=lambda *_: True,
    )
    assert r_exp["allowed"] is False and r_exp["reason"] == "approval_expired"

    # Valid TTL <= 60s WITHOUT verifier MUST remain BLOCKED (unverified_user_provenance)
    g_ok = {**g_long, "grant_id": "g-ok", "expires_at": now + 60.0}
    r_nover = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_ok,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
    )
    assert r_nover["allowed"] is False and r_nover["reason"] == "unverified_user_provenance"

    # Bad signature does NOT consume grant_id in ledger
    r_badsig = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_ok,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=lambda *_: False,
    )
    assert r_badsig["allowed"] is False and r_badsig["reason"] == "invalid_user_provenance_signature"

    # Verifier exception fails closed
    def _boom(*_):
        raise RuntimeError("boom")

    r_err = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_ok,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=_boom,
    )
    assert r_err["allowed"] is False and r_err["reason"] == "provenance_verification_error"

    # Valid verifier consumes grant once, replay rejected
    r_pass = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_ok,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=lambda *_: True,
    )
    assert r_pass["allowed"] is True
    r_rep = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=g_ok,
        expected_scope="repo:v4", grant_ledger=ledger, now_ts=now,
        provenance_verifier=lambda *_: True,
    )
    assert r_rep["allowed"] is False and r_rep["reason"] == "approval_already_consumed"

    # Corrupt ledger fails closed
    bad_ledger_path = tmp_path / "corrupt_ledger.json"
    bad_ledger_path.write_text("{corrupt", encoding="utf-8")
    bl = ApprovalGrantLedger(bad_ledger_path)
    with pytest.raises(PermissionError, match="unreadable"):
        bl.try_consume("any-id", action="git_push")

    # Shared file_lock recovers stale lock cleanly
    stale = tmp_path / "shared.lock"
    stale.write_text("99999|1|0", encoding="utf-8")
    old = time.time() - 30.0
    os.utime(stale, (old, old))
    with file_lock(stale, timeout_sec=1.0, stale_sec=10.0):
        assert stale.exists()
    assert not stale.exists()

    # SkillImprovementPipeline default has no verifier -> fail-closed
    pipe = SkillImprovementPipeline(tmp_path / "v4_iso")
    with pytest.raises(PermissionError):
        pipe.apply_profile_rule("bug_hunter", "x", supervisor_token="wrong")


def test_high_s_off_curve_cbor_and_standalone_helpers():
    chal = b"\x22" * 32
    cred_id = b"helper-cred-01"
    ad_raw = _make_auth_data("v4.approval.local", up=True, uv=True, sign_count=0, cred_id=cred_id)
    cd_raw = _make_client_data(chal, origin="https://v4.approval.local", cross_origin=False)
    digest = hashlib.sha256(ad_raw + hashlib.sha256(cd_raw).digest()).digest()
    px, py, sig64 = _cng_generate_and_sign(digest)
    sig_der = _p1363_to_der(sig64)

    # Standalone helpers positive
    cdata = wc.parse_client_data_json(cd_raw)
    adata = wc.parse_authenticator_data(ad_raw)
    assert wc.verify_rp_id_hash(adata, "v4.approval.local") is True
    assert wc.verify_rp_id_hash(adata, "evil.local") is False
    assert wc.verify_user_presence(adata) is True
    assert wc.verify_user_verification(adata) is True
    assert wc.verify_client_challenge(cdata, chal) is True
    assert wc.verify_client_challenge(cdata, b"\x33" * 32) is False
    assert wc.verify_origin(cdata, ["https://other.local", "https://v4.approval.local"]) is True
    assert wc.verify_origin(cdata, ["https://v4.approval.local.evil"]) is False
    assert wc.verify_cross_origin(cdata) is True
    ok_bind, _ = wc.verify_credential_binding(adata, cred_id, authenticator_type="windows_hello")
    assert ok_bind is True
    ok_sig, _ = wc.verify_assertion_signature(ad_raw, cd_raw, px, py, signature_der=sig_der)
    assert ok_sig is True

    # High-S DER and high-S P1363 strictly rejected
    r_i = int.from_bytes(sig64[:32], "big")
    s_i = int.from_bytes(sig64[32:], "big")
    high_s_p1363 = r_i.to_bytes(32, "big") + (wc.P256_ORDER - s_i).to_bytes(32, "big")
    high_s_der = _p1363_to_der(high_s_p1363)
    with pytest.raises(wc.CryptoError, match="high_s_signature_rejected"):
        wc.ecdsa_der_to_p1363(high_s_der)
    assert wc.bcrypt_verify_p256_signature(px, py, digest, high_s_p1363) is False

    # Off-curve P-256 point rejected
    with pytest.raises(wc.CryptoError, match="p256_point_not_on_curve"):
        wc.validate_p256_point(b"\x01" * 32, b"\x02" * 32)

    # Malformed CBOR extension data rejected when ED flag (0x80) is set
    bad_ed = hashlib.sha256(b"v4.approval.local").digest() + bytes([0x85]) + struct.pack(">I", 1) + b"\xFF"
    with pytest.raises(wc.CryptoError, match="malformed_cbor"):
        wc.parse_authenticator_data(bad_ed)
    # Valid canonical CBOR map {1: true} accepted
    good_ed = hashlib.sha256(b"v4.approval.local").digest() + bytes([0x85]) + struct.pack(">I", 1) + b"\xA1\x01\xF5"
    assert wc.parse_authenticator_data(good_ed).ed is True


def test_decision_gate_dispatch_id_diff_hash_binding_and_shared_file_lock(tmp_path: Path):
    import threading
    import time
    from core.kanban import file_lock
    from core.routing import evaluate_decision_gate

    grant = {
        "grant_id": "g-bind-286",
        "action": "git_push",
        "scope": "repo:v4",
        "dispatch_id": "dsp_abc123",
        "diff_sha256": "sha256:deadbeef",
        "issued_by": "user",
        "source": "explicit_user",
        "expires_at": time.time() + 30.0,
    }
    ledger = tmp_path / "grants.json"
    r_bad_did = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=grant,
        expected_scope="repo:v4", expected_dispatch_id="dsp_wrong",
        expected_diff_sha256="sha256:deadbeef", ledger_path=ledger,
        provenance_verifier=lambda g, a, s: True,
    )
    assert r_bad_did["allowed"] is False and r_bad_did["reason"] == "approval_dispatch_id_mismatch"

    r_bad_diff = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=grant,
        expected_scope="repo:v4", expected_dispatch_id="dsp_abc123",
        expected_diff_sha256="sha256:cafebabe", ledger_path=ledger,
        provenance_verifier=lambda g, a, s: True,
    )
    assert r_bad_diff["allowed"] is False and r_bad_diff["reason"] == "approval_diff_hash_mismatch"

    r_ok = evaluate_decision_gate(
        "git_push", actor_role="supervisor", approval_grant=grant,
        expected_scope="repo:v4", expected_dispatch_id="dsp_abc123",
        expected_diff_sha256="sha256:deadbeef", ledger_path=ledger,
        provenance_verifier=lambda g, a, s: True,
    )
    assert r_ok["allowed"] is True

    # Shared file_lock with thread_lock=None must serialize same-process threads via _LOCK_REGISTRY
    lk = tmp_path / "shared.lock"
    counter = tmp_path / "counter.txt"
    counter.write_text("0", encoding="utf-8")
    barrier = threading.Barrier(8)

    def _inc() -> None:
        barrier.wait()
        for _ in range(5):
            with file_lock(lk):
                val = int(counter.read_text(encoding="utf-8"))
                counter.write_text(str(val + 1), encoding="utf-8")

    threads = [threading.Thread(target=_inc) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert int(counter.read_text(encoding="utf-8")) == 40

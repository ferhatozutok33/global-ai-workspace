"""Native Windows CNG (bcrypt.dll) ECDSA P-256 & WebAuthn assertion verifier (stdlib only, fail-closed)."""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac
import json
import os
import struct
from dataclasses import dataclass
from typing import Any

# NIST P-256 (secp256r1) domain parameters (FIPS 186-4 / SEC 2)
P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
P256_A = P256_P - 3
P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
P256_HALF_ORDER = P256_ORDER // 2
BCRYPT_ECDSA_P256_ALGORITHM = "ECDSA_P256"
BCRYPT_ECCPUBLIC_BLOB = "ECCPUBLICBLOB"
BCRYPT_ECDSA_PUBLIC_P256_MAGIC = 0x31534345  # "ECS1"
BCRYPT_USE_SYSTEM_PREFERRED_RNG = 0x00000002
MAX_CLIENT_DATA_BYTES = 16384
MAX_RNG_BYTES = 65536


class CryptoError(ValueError):
    """Raised on any malformed input, unavailable native API, or failed verification (fail-closed)."""


@dataclass(frozen=True)
class AuthenticatorData:
    rp_id_hash: bytes
    flags: int
    up: bool
    uv: bool
    at: bool
    ed: bool
    sign_count: int
    aaguid: bytes | None = None
    credential_id: bytes | None = None


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    reason: str
    sign_count: int = 0
    credential_id_hex: str = ""
    signed_digest_hex: str = ""


def _load_bcrypt() -> ctypes.WinDLL:
    if os.name != "nt":
        raise CryptoError("native_cng_unavailable_non_windows")
    try:
        dll = ctypes.WinDLL("bcrypt.dll")
    except OSError as exc:
        raise CryptoError(f"native_cng_load_failed:{type(exc).__name__}") from exc

    dll.BCryptGenRandom.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.ULONG, wt.ULONG]
    dll.BCryptGenRandom.restype = wt.LONG
    dll.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.LPCWSTR, wt.ULONG
    ]
    dll.BCryptOpenAlgorithmProvider.restype = wt.LONG
    dll.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wt.ULONG]
    dll.BCryptCloseAlgorithmProvider.restype = wt.LONG
    dll.BCryptImportKeyPair.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wt.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wt.ULONG, wt.ULONG,
    ]
    dll.BCryptImportKeyPair.restype = wt.LONG
    dll.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
    dll.BCryptDestroyKey.restype = wt.LONG
    dll.BCryptVerifySignature.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.ULONG,
        ctypes.c_void_p, wt.ULONG, wt.ULONG,
    ]
    dll.BCryptVerifySignature.restype = wt.LONG
    return dll


def bcrypt_available() -> bool:
    """Return True if native Windows bcrypt.dll can be loaded."""
    try:
        _load_bcrypt()
        return True
    except CryptoError:
        return False


def bcrypt_gen_random(num_bytes: int) -> bytes:
    """Generate cryptographically secure random bytes using Windows BCryptGenRandom."""
    if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or not (1 <= num_bytes <= MAX_RNG_BYTES):
        raise CryptoError("invalid_rng_length")
    dll = _load_bcrypt()
    buf = ctypes.create_string_buffer(num_bytes)
    status = dll.BCryptGenRandom(None, buf, num_bytes, BCRYPT_USE_SYSTEM_PREFERRED_RNG)
    if status != 0:
        raise CryptoError(f"bcrypt_gen_random_failed:0x{status & 0xFFFFFFFF:08x}")
    return buf.raw


def _read_der_len(buf: bytes, pos: int) -> tuple[int, int]:
    if pos >= len(buf):
        raise CryptoError("malformed_der_truncated_len")
    first = buf[pos]
    pos += 1
    if first == 0x80:
        raise CryptoError("malformed_der_indefinite_len")
    if first < 0x80:
        return first, pos
    n_octets = first & 0x7F
    if n_octets == 0 or n_octets > 2 or pos + n_octets > len(buf):
        raise CryptoError("malformed_der_long_len")
    length = int.from_bytes(buf[pos:pos + n_octets], "big")
    if length < 0x80 or buf[pos] == 0x00:
        raise CryptoError("malformed_der_noncanonical_len")
    return length, pos + n_octets


def _read_der_int(buf: bytes, pos: int) -> tuple[int, int]:
    if pos >= len(buf) or buf[pos] != 0x02:
        raise CryptoError("malformed_der_expected_integer")
    length, pos = _read_der_len(buf, pos + 1)
    if length == 0 or pos + length > len(buf):
        raise CryptoError("malformed_der_integer_bounds")
    raw = buf[pos:pos + length]
    if raw[0] & 0x80:
        raise CryptoError("malformed_der_negative_integer")
    if length > 1 and raw[0] == 0x00 and not (raw[1] & 0x80):
        raise CryptoError("malformed_der_noncanonical_integer")
    return int.from_bytes(raw, "big"), pos + length


def validate_p256_point(x: bytes, y: bytes) -> None:
    """Validate that (x, y) is an affine point strictly on NIST P-256 (rejects off-curve/out-of-range)."""
    if len(x) != 32 or len(y) != 32:
        raise CryptoError("invalid_p256_public_key_length")
    xi = int.from_bytes(x, "big")
    yi = int.from_bytes(y, "big")
    if not (0 <= xi < P256_P and 0 <= yi < P256_P):
        raise CryptoError("p256_coordinate_out_of_range")
    if (yi * yi) % P256_P != (pow(xi, 3, P256_P) + P256_A * xi + P256_B) % P256_P:
        raise CryptoError("p256_point_not_on_curve")


def ecdsa_der_to_p1363(der_sig: bytes, coord_len: int = 32, *, require_low_s: bool = True) -> bytes:
    """Strictly convert an ASN.1 DER ECDSA P-256 signature into raw 64-byte IEEE P1363 (low-S policy)."""
    if not isinstance(der_sig, (bytes, bytearray)) or len(der_sig) < 8 or len(der_sig) > 74:
        raise CryptoError("malformed_der_size")
    data = bytes(der_sig)
    if data[0] != 0x30:
        raise CryptoError("malformed_der_expected_sequence")
    seq_len, pos = _read_der_len(data, 1)
    if pos + seq_len != len(data):
        raise CryptoError("malformed_der_trailing_bytes")
    r, pos = _read_der_int(data, pos)
    s, pos = _read_der_int(data, pos)
    if pos != len(data):
        raise CryptoError("malformed_der_extra_elements")
    if not (1 <= r < P256_ORDER and 1 <= s < P256_ORDER):
        raise CryptoError("ecdsa_scalar_out_of_range")
    if require_low_s and s > P256_HALF_ORDER:
        raise CryptoError("high_s_signature_rejected")
    return r.to_bytes(coord_len, "big") + s.to_bytes(coord_len, "big")


def bcrypt_verify_p256_signature(
    public_key_x: bytes,
    public_key_y: bytes,
    digest: bytes,
    signature_p1363: bytes,
    *,
    require_low_s: bool = True,
) -> bool:
    """Verify an ECDSA P-256 signature over a 32-byte SHA-256 digest via Windows CNG BCryptVerifySignature."""
    validate_p256_point(public_key_x, public_key_y)
    if len(digest) != 32:
        raise CryptoError("invalid_digest_length")
    if len(signature_p1363) != 64:
        raise CryptoError("invalid_p1363_signature_length")
    r = int.from_bytes(signature_p1363[:32], "big")
    s = int.from_bytes(signature_p1363[32:], "big")
    if not (1 <= r < P256_ORDER and 1 <= s < P256_ORDER):
        return False
    if require_low_s and s > P256_HALF_ORDER:
        return False

    dll = _load_bcrypt()
    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    status = dll.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), BCRYPT_ECDSA_P256_ALGORITHM, None, 0)
    if status != 0:
        raise CryptoError(f"bcrypt_open_alg_failed:0x{status & 0xFFFFFFFF:08x}")
    try:
        blob = struct.pack("<II", BCRYPT_ECDSA_PUBLIC_P256_MAGIC, 32) + public_key_x + public_key_y
        blob_buf = ctypes.create_string_buffer(blob, len(blob))
        status = dll.BCryptImportKeyPair(
            h_alg, None, BCRYPT_ECCPUBLIC_BLOB, ctypes.byref(h_key), blob_buf, len(blob), 0
        )
        if status != 0:
            raise CryptoError(f"bcrypt_import_key_failed:0x{status & 0xFFFFFFFF:08x}")
        dig_buf = ctypes.create_string_buffer(digest, 32)
        sig_buf = ctypes.create_string_buffer(signature_p1363, 64)
        v_status = dll.BCryptVerifySignature(h_key, None, dig_buf, 32, sig_buf, 64, 0)
        return v_status == 0
    finally:
        if h_key.value:
            dll.BCryptDestroyKey(h_key)
        if h_alg.value:
            dll.BCryptCloseAlgorithmProvider(h_alg, 0)


def _skip_cbor_item(buf: bytes, pos: int, depth: int = 0) -> int:
    """Strictly validate and advance past one deterministic CBOR item."""
    if depth > 8 or pos >= len(buf):
        raise CryptoError("malformed_cbor_bounds")
    initial = buf[pos]
    pos += 1
    major, ai = initial >> 5, initial & 0x1F
    if ai < 24:
        val = ai
    elif ai == 24:
        if pos + 1 > len(buf) or buf[pos] < 24:
            raise CryptoError("malformed_cbor_int")
        val = buf[pos]
        pos += 1
    elif ai == 25:
        if pos + 2 > len(buf):
            raise CryptoError("malformed_cbor_truncated")
        val = int.from_bytes(buf[pos:pos + 2], "big")
        if val <= 0xFF:
            raise CryptoError("malformed_cbor_noncanonical_int")
        pos += 2
    elif ai == 26:
        if pos + 4 > len(buf):
            raise CryptoError("malformed_cbor_truncated")
        val = int.from_bytes(buf[pos:pos + 4], "big")
        if val <= 0xFFFF:
            raise CryptoError("malformed_cbor_noncanonical_int")
        pos += 4
    elif ai == 27:
        if pos + 8 > len(buf):
            raise CryptoError("malformed_cbor_truncated")
        val = int.from_bytes(buf[pos:pos + 8], "big")
        if val <= 0xFFFFFFFF:
            raise CryptoError("malformed_cbor_noncanonical_int")
        pos += 8
    else:
        raise CryptoError("malformed_cbor_indefinite")

    if major in (0, 1):
        return pos
    if major in (2, 3):
        if pos + val > len(buf):
            raise CryptoError("malformed_cbor_bytes_truncated")
        if major == 3:
            try:
                buf[pos:pos + val].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CryptoError("malformed_cbor_utf8") from exc
        return pos + val
    if major == 4:
        for _ in range(val):
            pos = _skip_cbor_item(buf, pos, depth + 1)
        return pos
    if major == 5:
        for _ in range(val):
            pos = _skip_cbor_item(buf, pos, depth + 1)
            pos = _skip_cbor_item(buf, pos, depth + 1)
        return pos
    if major == 6:
        return _skip_cbor_item(buf, pos, depth + 1)
    if ai in (20, 21, 22, 23):
        return pos
    raise CryptoError("malformed_cbor_simple")


def parse_authenticator_data(auth_data: bytes) -> AuthenticatorData:
    """Strictly parse WebAuthn authenticatorData (minimum 37 bytes + optional attested credential data & CBOR)."""
    if not isinstance(auth_data, (bytes, bytearray)) or len(auth_data) < 37:
        raise CryptoError("malformed_authenticator_data_too_short")
    buf = bytes(auth_data)
    rp_id_hash = buf[:32]
    flags = buf[32]
    sign_count = struct.unpack(">I", buf[33:37])[0]
    up = bool(flags & 0x01)
    uv = bool(flags & 0x04)
    at = bool(flags & 0x40)
    ed = bool(flags & 0x80)
    aaguid: bytes | None = None
    cred_id: bytes | None = None
    pos = 37
    if at:
        if len(buf) < 55:
            raise CryptoError("malformed_attested_credential_data")
        aaguid = buf[37:53]
        cred_len = struct.unpack(">H", buf[53:55])[0]
        if cred_len == 0 or 55 + cred_len > len(buf):
            raise CryptoError("malformed_credential_id_length")
        cred_id = buf[55:55 + cred_len]
        pos = 55 + cred_len
        if pos < len(buf):
            pos = _skip_cbor_item(buf, pos)
    if ed:
        if pos >= len(buf):
            raise CryptoError("malformed_missing_extension_cbor")
        pos = _skip_cbor_item(buf, pos)
    if pos != len(buf):
        raise CryptoError("malformed_authenticator_data_trailing_bytes")
    return AuthenticatorData(
        rp_id_hash=rp_id_hash,
        flags=flags,
        up=up,
        uv=uv,
        at=at,
        ed=ed,
        sign_count=sign_count,
        aaguid=aaguid,
        credential_id=cred_id,
    )


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise CryptoError("malformed_client_data_duplicate_key")
        obj[k] = v
    return obj


def _reject_bad_constant(val: str) -> Any:
    raise CryptoError(f"malformed_client_data_constant:{val}")


def parse_client_data_json(raw: bytes) -> dict[str, Any]:
    """Strictly parse WebAuthn clientDataJSON (UTF-8, no duplicate keys, required fields validated)."""
    if not isinstance(raw, (bytes, bytearray)) or not (2 <= len(raw) <= MAX_CLIENT_DATA_BYTES):
        raise CryptoError("malformed_client_data_size")
    try:
        text = bytes(raw).decode("utf-8")
        obj = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_bad_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoError(f"malformed_client_data_json:{type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise CryptoError("malformed_client_data_not_object")
    for field in ("type", "challenge", "origin"):
        if not isinstance(obj.get(field), str) or not obj[field]:
            raise CryptoError(f"malformed_client_data_missing_{field}")
    if "crossOrigin" in obj and not isinstance(obj["crossOrigin"], bool):
        raise CryptoError("malformed_client_data_cross_origin_type")
    return obj


def _b64url_decode_strict(val: str) -> bytes:
    if not val or any(c in val for c in ("=", "+", "/", "\n", "\r", " ")):
        raise CryptoError("malformed_b64url")
    pad = "=" * ((4 - len(val) % 4) % 4)
    try:
        return base64.urlsafe_b64decode((val + pad).encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise CryptoError("malformed_b64url") from exc


def verify_rp_id_hash(auth_data: AuthenticatorData, expected_rp_id: str) -> bool:
    """Verify SHA-256(expected_rp_id) matches authenticatorData.rp_id_hash in constant time."""
    if not expected_rp_id:
        return False
    return hmac.compare_digest(auth_data.rp_id_hash, hashlib.sha256(expected_rp_id.encode("utf-8")).digest())


def verify_user_presence(auth_data: AuthenticatorData) -> bool:
    """Require UP flag (0x01) in authenticatorData."""
    return bool(auth_data.up)


def verify_user_verification(auth_data: AuthenticatorData) -> bool:
    """Require UV flag (0x04) in authenticatorData."""
    return bool(auth_data.uv)


def verify_client_challenge(client_data: dict[str, Any], expected_challenge: bytes) -> bool:
    """Verify clientDataJSON.challenge matches expected_challenge bytes in constant time."""
    if not expected_challenge:
        return False
    chal_bytes = _b64url_decode_strict(client_data["challenge"])
    return hmac.compare_digest(chal_bytes, expected_challenge)


def verify_origin(client_data: dict[str, Any], allowed_origins: list[str] | tuple[str, ...] | set[str] | str) -> bool:
    """Verify clientDataJSON.origin matches an allowlisted origin exactly."""
    origins = [allowed_origins] if isinstance(allowed_origins, str) else list(allowed_origins)
    got = client_data.get("origin", "")
    if not isinstance(got, str) or not got:
        return False
    return any(isinstance(o, str) and hmac.compare_digest(got.encode("utf-8"), o.encode("utf-8")) for o in origins)


def verify_cross_origin(client_data: dict[str, Any], *, allow_cross_origin: bool = False) -> bool:
    """Reject crossOrigin=True by default and reject non-boolean values."""
    co = client_data.get("crossOrigin", False)
    if not isinstance(co, bool):
        return False
    return True if allow_cross_origin else (co is False)


def verify_credential_binding(
    adata: AuthenticatorData,
    expected_credential_id: bytes,
    *,
    presented_credential_id: bytes | None = None,
    authenticator_type: str = "windows_hello",
    previous_sign_count: int = 0,
) -> tuple[bool, str]:
    """Verify credential ID binding and platform vs roaming signCount rules."""
    if presented_credential_id is not None:
        if not hmac.compare_digest(presented_credential_id, expected_credential_id):
            return False, "credential_id_mismatch"
    elif adata.credential_id is None:
        return False, "credential_id_missing"
    if adata.credential_id is not None and not hmac.compare_digest(adata.credential_id, expected_credential_id):
        return False, "attested_credential_id_mismatch"
    if authenticator_type == "roaming_fido2":
        if adata.sign_count == 0 or adata.sign_count <= previous_sign_count:
            return False, "roaming_sign_count_invalid"
    else:
        if previous_sign_count > 0 and adata.sign_count != 0 and adata.sign_count <= previous_sign_count:
            return False, "windows_hello_sign_count_regression"
    return True, "ok"


def verify_assertion_signature(
    authenticator_data: bytes,
    client_data_json: bytes,
    public_key_x: bytes,
    public_key_y: bytes,
    *,
    signature_der: bytes | None = None,
    signature_p1363: bytes | None = None,
    require_low_s: bool = True,
) -> tuple[bool, str]:
    """Verify ECDSA P-256 signature over SHA256(authenticatorData || SHA256(clientDataJSON)) via CNG."""
    if (signature_der is None) == (signature_p1363 is None):
        return False, "provide_exactly_one_signature_format"
    sig64 = ecdsa_der_to_p1363(signature_der, require_low_s=require_low_s) if signature_der is not None else bytes(signature_p1363 or b"")
    client_hash = hashlib.sha256(client_data_json).digest()
    signed_digest = hashlib.sha256(bytes(authenticator_data) + client_hash).digest()
    ok = bcrypt_verify_p256_signature(public_key_x, public_key_y, signed_digest, sig64, require_low_s=require_low_s)
    return ok, signed_digest.hex()


def verify_webauthn_assertion(
    *,
    authenticator_data: bytes,
    client_data_json: bytes,
    expected_rp_id: str,
    expected_origin: str,
    expected_challenge: bytes,
    public_key_x: bytes,
    public_key_y: bytes,
    expected_credential_id: bytes,
    presented_credential_id: bytes | None = None,
    signature_der: bytes | None = None,
    signature_p1363: bytes | None = None,
    authenticator_type: str = "windows_hello",
    previous_sign_count: int = 0,
    require_low_s: bool = True,
) -> VerificationResult:
    """Verify a WebAuthn ECDSA P-256 assertion end-to-end with native Windows CNG (fail-closed)."""
    if authenticator_type not in {"windows_hello", "roaming_fido2"}:
        return VerificationResult(False, "unsupported_authenticator_type")
    if (signature_der is None) == (signature_p1363 is None):
        return VerificationResult(False, "provide_exactly_one_signature_format")
    if not expected_rp_id or not expected_origin or not expected_challenge or not expected_credential_id:
        return VerificationResult(False, "missing_expected_binding")
    if previous_sign_count < 0:
        return VerificationResult(False, "invalid_previous_sign_count")

    try:
        cdata = parse_client_data_json(client_data_json)
        if cdata["type"] != "webauthn.get":
            return VerificationResult(False, "invalid_client_data_type")
        if not verify_cross_origin(cdata, allow_cross_origin=False):
            return VerificationResult(False, "cross_origin_rejected")
        if not verify_origin(cdata, expected_origin):
            return VerificationResult(False, "origin_mismatch")
        if not verify_client_challenge(cdata, expected_challenge):
            return VerificationResult(False, "challenge_mismatch")

        adata = parse_authenticator_data(authenticator_data)
        if not verify_rp_id_hash(adata, expected_rp_id):
            return VerificationResult(False, "rp_id_hash_mismatch")
        if not verify_user_presence(adata):
            return VerificationResult(False, "user_presence_missing")
        if not verify_user_verification(adata):
            return VerificationResult(False, "user_verification_missing")

        cred_ok, cred_reason = verify_credential_binding(
            adata,
            expected_credential_id,
            presented_credential_id=presented_credential_id,
            authenticator_type=authenticator_type,
            previous_sign_count=previous_sign_count,
        )
        if not cred_ok:
            return VerificationResult(False, cred_reason)

        ok, digest_hex = verify_assertion_signature(
            authenticator_data,
            client_data_json,
            public_key_x,
            public_key_y,
            signature_der=signature_der,
            signature_p1363=signature_p1363,
            require_low_s=require_low_s,
        )
        if not ok:
            return VerificationResult(False, "invalid_signature")
        return VerificationResult(
            True,
            "verified",
            sign_count=adata.sign_count,
            credential_id_hex=expected_credential_id.hex(),
            signed_digest_hex=digest_hex,
        )
    except CryptoError as exc:
        return VerificationResult(False, str(exc))
    except Exception:
        return VerificationResult(False, "verification_internal_error")

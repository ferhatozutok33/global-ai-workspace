"""On-demand Windows Hello / NCrypt Passport KSP helper (NO daemon, explicit user action only)."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from typing import Any

MS_PASSPORT_KSP = "Microsoft Passport Key Storage Provider"
MS_PLATFORM_CRYPTO_PROVIDER = "Microsoft Platform Crypto Provider"
NCRYPT_ECDSA_P256_ALGORITHM = "ECDSA_P256"
NCRYPT_EXPORT_POLICY_PROPERTY = "Export Policy"
NCRYPT_UI_POLICY_PROPERTY = "UI Policy"
NCRYPT_USE_CONTEXT_PROPERTY = "Use Context"
NCRYPT_WINDOW_HANDLE_PROPERTY = "HWND Handle"
NCRYPT_OVERWRITE_KEY_FLAG = 0x00000080
NCRYPT_UI_FORCE_HIGH_PROTECTION_FLAG = 0x00000002
BCRYPT_ECCPUBLIC_BLOB = "ECCPUBLICBLOB"


class _NCryptUIPolicy(ctypes.Structure):
    _fields_ = [
        ("dwVersion", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("pszCreationTitle", wt.LPCWSTR),
        ("pszFriendlyName", wt.LPCWSTR),
        ("pszDescription", wt.LPCWSTR),
    ]


def check_hello_readiness() -> dict[str, Any]:
    """Read-only probe of WebAuthn API and Windows KSP availability (zero UI, zero keys)."""
    if os.name != "nt":
        return {"ok": False, "reason": "non_windows"}
    out: dict[str, Any] = {"ok": True}
    try:
        wa = ctypes.WinDLL("webauthn.dll")
        wa.WebAuthNGetApiVersionNumber.argtypes = []
        wa.WebAuthNGetApiVersionNumber.restype = wt.DWORD
        wa.WebAuthNIsUserVerifyingPlatformAuthenticatorAvailable.argtypes = [ctypes.POINTER(wt.BOOL)]
        wa.WebAuthNIsUserVerifyingPlatformAuthenticatorAvailable.restype = ctypes.c_long
        avail = wt.BOOL(False)
        hr = wa.WebAuthNIsUserVerifyingPlatformAuthenticatorAvailable(ctypes.byref(avail))
        out["webauthn_api_version"] = int(wa.WebAuthNGetApiVersionNumber())
        out["platform_authenticator_available"] = bool(avail.value)
        out["platform_authenticator_hresult"] = f"0x{hr & 0xFFFFFFFF:08x}"
    except OSError as exc:
        out["webauthn_error"] = type(exc).__name__

    try:
        nc = ctypes.WinDLL("ncrypt.dll")
        nc.NCryptOpenStorageProvider.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.ULONG]
        nc.NCryptOpenStorageProvider.restype = wt.LONG
        nc.NCryptFreeObject.argtypes = [ctypes.c_void_p]
        for label, name in (("passport_ksp", MS_PASSPORT_KSP), ("tpm_platform_ksp", MS_PLATFORM_CRYPTO_PROVIDER)):
            h = ctypes.c_void_p()
            st = nc.NCryptOpenStorageProvider(ctypes.byref(h), name, 0)
            out[label] = f"0x{st & 0xFFFFFFFF:08x}"
            if h.value:
                nc.NCryptFreeObject(h)
    except OSError as exc:
        out["ncrypt_error"] = type(exc).__name__
    return out


def _load_ncrypt() -> ctypes.WinDLL:
    if os.name != "nt":
        raise RuntimeError("Windows NCrypt unavailable on non-Windows platform")
    nc = ctypes.WinDLL("ncrypt.dll")
    nc.NCryptOpenStorageProvider.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.ULONG]
    nc.NCryptOpenStorageProvider.restype = wt.LONG
    nc.NCryptCreatePersistedKey.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, wt.DWORD
    ]
    nc.NCryptCreatePersistedKey.restype = wt.LONG
    nc.NCryptOpenKey.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wt.LPCWSTR, wt.DWORD, wt.DWORD
    ]
    nc.NCryptOpenKey.restype = wt.LONG
    nc.NCryptSetProperty.argtypes = [ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD, wt.DWORD]
    nc.NCryptSetProperty.restype = wt.LONG
    nc.NCryptFinalizeKey.argtypes = [ctypes.c_void_p, wt.DWORD]
    nc.NCryptFinalizeKey.restype = wt.LONG
    nc.NCryptExportKey.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p,
        ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD,
    ]
    nc.NCryptExportKey.restype = wt.LONG
    nc.NCryptSignHash.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
        ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD,
    ]
    nc.NCryptSignHash.restype = wt.LONG
    nc.NCryptFreeObject.argtypes = [ctypes.c_void_p]
    nc.NCryptFreeObject.restype = wt.LONG
    return nc


def enroll_non_exportable_p256_key(
    key_name: str,
    *,
    provider: str = MS_PASSPORT_KSP,
    confirm_user_enrollment: bool = False,
) -> dict[str, str]:
    """Create a non-exportable, high-protection ECDSA P-256 key (requires explicit opt-in!)."""
    if not confirm_user_enrollment:
        raise PermissionError("Explicit user approval required before Windows Hello/TPM enrollment")
    nc = _load_ncrypt()
    h_prov = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    st = nc.NCryptOpenStorageProvider(ctypes.byref(h_prov), provider, 0)
    if st != 0:
        raise RuntimeError(f"NCryptOpenStorageProvider failed: 0x{st & 0xFFFFFFFF:08x}")
    try:
        st = nc.NCryptCreatePersistedKey(
            h_prov, ctypes.byref(h_key), NCRYPT_ECDSA_P256_ALGORITHM, key_name, 0, NCRYPT_OVERWRITE_KEY_FLAG
        )
        if st != 0:
            raise RuntimeError(f"NCryptCreatePersistedKey failed: 0x{st & 0xFFFFFFFF:08x}")
        # Export policy = 0 -> private key cannot be exported (even plaintext or wrapped).
        zero = wt.DWORD(0)
        st = nc.NCryptSetProperty(
            h_key, NCRYPT_EXPORT_POLICY_PROPERTY, ctypes.byref(zero), ctypes.sizeof(zero), 0
        )
        if st != 0:
            raise RuntimeError(f"NCryptSetProperty(Export Policy) failed: 0x{st & 0xFFFFFFFF:08x}")
        policy = _NCryptUIPolicy(
            dwVersion=1,
            dwFlags=NCRYPT_UI_FORCE_HIGH_PROTECTION_FLAG,
            pszCreationTitle="V4 Approval Key Enrollment",
            pszFriendlyName="V4 Trusted Approval Key",
            pszDescription="Requires Windows Hello/PIN user verification for every high-impact approval.",
        )
        st = nc.NCryptSetProperty(
            h_key, NCRYPT_UI_POLICY_PROPERTY, ctypes.byref(policy), ctypes.sizeof(policy), 0
        )
        if st != 0:
            raise RuntimeError(f"NCryptSetProperty(UI Policy) failed: 0x{st & 0xFFFFFFFF:08x}")
        st = nc.NCryptFinalizeKey(h_key, 0)
        if st != 0:
            raise RuntimeError(f"NCryptFinalizeKey failed: 0x{st & 0xFFFFFFFF:08x}")
        cb = wt.DWORD(0)
        st = nc.NCryptExportKey(h_key, None, BCRYPT_ECCPUBLIC_BLOB, None, None, 0, ctypes.byref(cb), 0)
        if st != 0 or cb.value < 72:
            raise RuntimeError(f"NCryptExportKey size failed: 0x{st & 0xFFFFFFFF:08x}")
        pub = ctypes.create_string_buffer(cb.value)
        st = nc.NCryptExportKey(h_key, None, BCRYPT_ECCPUBLIC_BLOB, None, pub, cb.value, ctypes.byref(cb), 0)
        if st != 0:
            raise RuntimeError(f"NCryptExportKey failed: 0x{st & 0xFFFFFFFF:08x}")
        return {"provider": provider, "key_name": key_name, "pub_xy_hex": pub.raw[8:72].hex()}
    finally:
        if h_key.value:
            nc.NCryptFreeObject(h_key)
        if h_prov.value:
            nc.NCryptFreeObject(h_prov)


def sign_challenge_digest_interactive(
    key_name: str,
    digest32: bytes,
    context_text: str,
    *,
    provider: str = MS_PASSPORT_KSP,
    hwnd: int = 0,
) -> bytes:
    """Sign a 32-byte digest with forced interactive user verification (never NCRYPT_SILENT_FLAG)."""
    if len(digest32) != 32:
        raise ValueError("digest32 must be exactly 32 bytes")
    nc = _load_ncrypt()
    h_prov = ctypes.c_void_p()
    h_key = ctypes.c_void_p()
    st = nc.NCryptOpenStorageProvider(ctypes.byref(h_prov), provider, 0)
    if st != 0:
        raise RuntimeError(f"NCryptOpenStorageProvider failed: 0x{st & 0xFFFFFFFF:08x}")
    try:
        st = nc.NCryptOpenKey(h_prov, ctypes.byref(h_key), key_name, 0, 0)
        if st != 0:
            raise RuntimeError(f"NCryptOpenKey failed: 0x{st & 0xFFFFFFFF:08x}")
        ctx_buf = ctypes.create_unicode_buffer(context_text[:200])
        nc.NCryptSetProperty(h_key, NCRYPT_USE_CONTEXT_PROPERTY, ctx_buf, ctypes.sizeof(ctx_buf), 0)
        if hwnd:
            hw = ctypes.c_void_p(hwnd)
            nc.NCryptSetProperty(h_key, NCRYPT_WINDOW_HANDLE_PROPERTY, ctypes.byref(hw), ctypes.sizeof(hw), 0)
        dig_buf = ctypes.create_string_buffer(digest32, 32)
        sig_cb = wt.DWORD(0)
        st = nc.NCryptSignHash(h_key, None, dig_buf, 32, None, 0, ctypes.byref(sig_cb), 0)
        if st != 0 or sig_cb.value != 64:
            raise RuntimeError(f"NCryptSignHash size failed: 0x{st & 0xFFFFFFFF:08x}")
        sig_buf = ctypes.create_string_buffer(64)
        st = nc.NCryptSignHash(h_key, None, dig_buf, 32, sig_buf, 64, ctypes.byref(sig_cb), 0)
        if st != 0:
            raise RuntimeError(f"NCryptSignHash failed: 0x{st & 0xFFFFFFFF:08x}")
        return sig_buf.raw[:64]
    finally:
        if h_key.value:
            nc.NCryptFreeObject(h_key)
        if h_prov.value:
            nc.NCryptFreeObject(h_prov)

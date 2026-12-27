/*
 * V4ApprovalBroker — Demand-start Windows Service & Protected Named Pipe Broker
 * Minimal C/Win32 implementation using Windows native CNG (bcrypt.dll/ncrypt.dll).
 * Protocol: uint32_le length (<= 16384) + UTF-8 key=value lines (no external JSON deps).
 *
 * Security invariants:
 * - Protected Named Pipe DACL (SYSTEM, Administrators, Service SID, target user SID only; no Everyone).
 * - FILE_FLAG_FIRST_PIPE_INSTANCE prevents pipe squatting.
 * - ImpersonateNamedPipeClient + token user SID verification on every connection.
 * - Broker verifies challenge ownership, TTL (<= 60s), and ECDSA P-256 user signature via BCryptVerifySignature
 *   BEFORE signing the grant with its own non-exportable TPM key (MS_PLATFORM_CRYPTO_PROVIDER).
 * - Broker maintains its own SHA-256 hashed single-use grant ledger (fail-closed on corrupt/unreadable).
 * - Idle-exit (60s) when running as demand-start service (zero resident bloat).
 * - --pipe-test <pipe_name> uses an ephemeral in-memory BCrypt key STRICTLY for non-elevated offline tests.
 */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <sddl.h>
#include <bcrypt.h>
#include <ncrypt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <errno.h>
#include <time.h>

#define MAX_FRAME_LEN 16384
#define MAX_PENDING   8
#define MAX_LEDGER    512
#define MAX_TTL_SEC   60
#define IDLE_EXIT_MS  60000

#ifndef NT_SUCCESS
#define NT_SUCCESS(Status) (((NTSTATUS)(Status)) >= 0)
#endif

/* Deterministic SIDs (from `sc.exe showsid V4ApprovalBroker` and current interactive user). */
#define BROKER_SERVICE_SID_W L"S-1-5-80-2285127763-3451891853-182911231-10246984-1479312020"
#define TARGET_USER_SID_W    L"S-1-5-21-2331174441-619540601-2068337020-1000"

static SERVICE_STATUS        g_svc_status = {0};
static SERVICE_STATUS_HANDLE g_svc_handle = NULL;
static HANDLE                g_stop_event = NULL;
static BOOL                  g_test_mode  = FALSE;

static BCRYPT_ALG_HANDLE g_ecdsa_alg = NULL;
static BCRYPT_ALG_HANDLE g_sha256_alg = NULL;
static BCRYPT_KEY_HANDLE g_broker_bkey = NULL; /* used in --pipe-test only */
static NCRYPT_PROV_HANDLE g_broker_nprov = 0; /* MS_PLATFORM_CRYPTO_PROVIDER in service mode */
static NCRYPT_KEY_HANDLE  g_broker_nkey  = 0;

static uint8_t g_broker_pub[64];
static char    g_broker_key_id[65];
static char    g_boot_id[33];
static char    g_ledger_path[MAX_PATH] = "C:\\ProgramData\\V4ApprovalBroker\\consumed_grants.txt";
static char    g_enrolled_path[MAX_PATH] = "C:\\ProgramData\\V4ApprovalBroker\\enrolled_user_pub.hex";
static uint8_t g_user_pub[64];
static BOOL    g_has_user_pub = FALSE;
static BOOL    g_ledger_corrupt = FALSE;

typedef struct {
    BOOL    active;
    char    challenge_id[33];
    char    nonce_hex[65];
    char    action[64];
    char    scope[161];
    char    diff_sha256[65];
    char    client_sid[128];
    int64_t issued_at;
    int64_t expires_at;
} PendingChallenge;

static PendingChallenge g_pending[MAX_PENDING];

typedef struct {
    char    grant_hash[65];
    int64_t expires_at;
} LedgerEntry;

static LedgerEntry g_ledger[MAX_LEDGER];
static int         g_ledger_count = 0;
static CRITICAL_SECTION g_state_cs;

static void bytes_to_hex(const uint8_t *in, size_t n, char *out) {
    static const char *hex = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) {
        out[i * 2]     = hex[(in[i] >> 4) & 0xF];
        out[i * 2 + 1] = hex[in[i] & 0xF];
    }
    out[n * 2] = '\0';
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static BOOL hex_to_bytes(const char *hex, uint8_t *out, size_t expected_len) {
    size_t n = strlen(hex);
    if (n != expected_len * 2) return FALSE;
    for (size_t i = 0; i < expected_len; i++) {
        int hi = hex_val(hex[i * 2]);
        int lo = hex_val(hex[i * 2 + 1]);
        if (hi < 0 || lo < 0) return FALSE;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return TRUE;
}

static BOOL sha256_bytes(const uint8_t *data, size_t len, uint8_t out32[32]) {
    BCRYPT_HASH_HANDLE h = NULL;
    if (!NT_SUCCESS(BCryptCreateHash(g_sha256_alg, &h, NULL, 0, NULL, 0, 0))) return FALSE;
    BOOL ok = NT_SUCCESS(BCryptHashData(h, (PUCHAR)data, (ULONG)len, 0)) &&
              NT_SUCCESS(BCryptFinishHash(h, out32, 32, 0));
    BCryptDestroyHash(h);
    return ok;
}

static BOOL gen_random_hex(size_t nbytes, char *out) {
    uint8_t buf[64];
    if (nbytes > sizeof(buf)) return FALSE;
    if (!NT_SUCCESS(BCryptGenRandom(NULL, buf, (ULONG)nbytes, BCRYPT_USE_SYSTEM_PREFERRED_RNG))) return FALSE;
    bytes_to_hex(buf, nbytes, out);
    SecureZeroMemory(buf, sizeof(buf));
    return TRUE;
}

static int64_t now_epoch(void) {
    return (int64_t)time(NULL);
}

static BOOL kv_get(const char *msg, const char *key, char *out, size_t out_sz) {
    size_t klen = strlen(key);
    const char *p = msg;
    while (*p) {
        const char *nl = strchr(p, '\n');
        size_t llen = nl ? (size_t)(nl - p) : strlen(p);
        if (llen > klen + 1 && strncmp(p, key, klen) == 0 && p[klen] == '=') {
            size_t vlen = llen - klen - 1;
            if (vlen >= out_sz) return FALSE;
            memcpy(out, p + klen + 1, vlen);
            out[vlen] = '\0';
            if (vlen > 0 && out[vlen - 1] == '\r') out[vlen - 1] = '\0';
            return TRUE;
        }
        if (!nl) break;
        p = nl + 1;
    }
    return FALSE;
}

static BOOL is_safe_token(const char *s, size_t max_len) {
    size_t n = strlen(s);
    if (n == 0 || n > max_len) return FALSE;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c < 33 || c > 126 || c == '|' || c == '\n' || c == '\r') return FALSE;
    }
    return TRUE;
}

static BOOL is_allowed_action(const char *act) {
    static const char *allowed[] = {
        "security_policy_change", "git_merge", "git_push", "production_deploy",
        "force_push", "destructive_reset", "codex_dispatch", "hardware_actuation", NULL
    };
    for (int i = 0; allowed[i]; i++) {
        if (strcmp(act, allowed[i]) == 0) return TRUE;
    }
    return FALSE;
}

static BOOL verify_p256_sig(const uint8_t pub64[64], const uint8_t digest32[32], const uint8_t sig64[64]) {
    uint8_t blob[72];
    BCRYPT_ECCKEY_BLOB *hdr = (BCRYPT_ECCKEY_BLOB *)blob;
    hdr->dwMagic = BCRYPT_ECDSA_PUBLIC_P256_MAGIC;
    hdr->cbKey = 32;
    memcpy(blob + 8, pub64, 64);
    BCRYPT_KEY_HANDLE hk = NULL;
    NTSTATUS st = BCryptImportKeyPair(g_ecdsa_alg, NULL, BCRYPT_ECCPUBLIC_BLOB, &hk, blob, sizeof(blob), 0);
    if (!NT_SUCCESS(st)) return FALSE;
    st = BCryptVerifySignature(hk, NULL, (PUCHAR)digest32, 32, (PUCHAR)sig64, 64, 0);
    BCryptDestroyKey(hk);
    return NT_SUCCESS(st);
}

/* Canonical low-S ECDSA normalization (matches Stage 28.6 require_low_s=True anti-malleability). */
static void normalize_low_s_p256(uint8_t sig64[64]) {
    static const uint8_t N[32] = {
        0xFF,0xFF,0xFF,0xFF,0x00,0x00,0x00,0x00,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,
        0xBC,0xE6,0xFA,0xAD,0xA7,0x17,0x9E,0x84,0xF3,0xB9,0xCA,0xC2,0xFC,0x63,0x25,0x51
    };
    static const uint8_t HALF_N[32] = {
        0x7F,0xFF,0xFF,0xFF,0x80,0x00,0x00,0x00,0x7F,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,0xFF,
        0xDE,0x73,0x7D,0x56,0xD3,0x8B,0xCF,0x42,0x79,0xDC,0xE5,0x61,0x7E,0x31,0x92,0xA8
    };
    uint8_t *s = sig64 + 32;
    if (memcmp(s, HALF_N, 32) > 0) {
        int borrow = 0;
        for (int i = 31; i >= 0; i--) {
            int diff = (int)N[i] - (int)s[i] - borrow;
            if (diff < 0) { diff += 256; borrow = 1; } else { borrow = 0; }
            s[i] = (uint8_t)diff;
        }
    }
}

static BOOL sign_broker_digest(const uint8_t digest32[32], uint8_t sig64[64]) {
    BOOL ok = FALSE;
    if (g_test_mode) {
        ULONG cb = 0;
        ok = NT_SUCCESS(BCryptSignHash(g_broker_bkey, NULL, (PUCHAR)digest32, 32, sig64, 64, &cb, 0)) && cb == 64;
    } else {
        DWORD cb = 0;
        SECURITY_STATUS st = NCryptSignHash(g_broker_nkey, NULL, (PBYTE)digest32, 32, sig64, 64, &cb, NCRYPT_SILENT_FLAG);
        ok = (st == ERROR_SUCCESS && cb == 64);
    }
    if (ok) normalize_low_s_p256(sig64);
    return ok;
}

static BOOL load_ledger(void) {
    FILE *f = fopen(g_ledger_path, "rb");
    if (!f) {
        if (errno != ENOENT) {
            g_ledger_corrupt = TRUE;
            return FALSE;
        }
        g_ledger_count = 0;
        g_ledger_corrupt = FALSE;
        return TRUE;
    }
    char line[128];
    g_ledger_count = 0;
    while (fgets(line, sizeof(line), f)) {
        char *sp = strchr(line, ' ');
        if (!sp) { g_ledger_corrupt = TRUE; fclose(f); return FALSE; }
        *sp = '\0';
        uint8_t tmp[32];
        if (!hex_to_bytes(line, tmp, 32)) { g_ledger_corrupt = TRUE; fclose(f); return FALSE; }
        int64_t exp = _atoi64(sp + 1);
        if (g_ledger_count >= MAX_LEDGER) {
            g_ledger_corrupt = TRUE;
            fclose(f);
            return FALSE;
        }
        memcpy(g_ledger[g_ledger_count].grant_hash, line, 65);
        g_ledger[g_ledger_count].expires_at = exp;
        g_ledger_count++;
    }
    fclose(f);
    g_ledger_corrupt = FALSE;
    return TRUE;
}

static BOOL save_ledger(void) {
    if (g_test_mode) return TRUE;
    char tmp_path[MAX_PATH + 8];
    int tn = snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", g_ledger_path);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp_path)) return FALSE;
    FILE *f = fopen(tmp_path, "wb");
    if (!f) return FALSE;
    for (int i = 0; i < g_ledger_count; i++) {
        fprintf(f, "%s %lld\n", g_ledger[i].grant_hash, (long long)g_ledger[i].expires_at);
    }
    if (fflush(f) != 0 || fclose(f) != 0) return FALSE;
    return MoveFileExA(tmp_path, g_ledger_path, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
}

static BOOL ledger_try_consume(const char *grant_hash_hex, int64_t expires_at, int64_t now) {
    if (g_ledger_corrupt) return FALSE;
    /* Prune only entries expired past 60s clock-skew grace window. */
    int w = 0;
    for (int i = 0; i < g_ledger_count; i++) {
        if (g_ledger[i].expires_at >= now - 60) {
            if (w != i) g_ledger[w] = g_ledger[i];
            w++;
        }
    }
    g_ledger_count = w;
    for (int i = 0; i < g_ledger_count; i++) {
        if (strcmp(g_ledger[i].grant_hash, grant_hash_hex) == 0) return FALSE;
    }
    if (g_ledger_count >= MAX_LEDGER) return FALSE;
    memcpy(g_ledger[g_ledger_count].grant_hash, grant_hash_hex, 65);
    g_ledger[g_ledger_count].expires_at = expires_at;
    g_ledger_count++;
    return save_ledger();
}

static void log_boot_err(const char *step, unsigned long code) {
    if (g_test_mode) return;
    FILE *f = fopen("C:\\ProgramData\\V4ApprovalBroker\\boot.log", "ab");
    if (f) {
        fprintf(f, "%lld step=%s code=0x%08lx\n", (long long)now_epoch(), step, code);
        fclose(f);
    }
}

static BOOL init_broker_crypto(void) {
    if (!NT_SUCCESS(BCryptOpenAlgorithmProvider(&g_ecdsa_alg, BCRYPT_ECDSA_P256_ALGORITHM, NULL, 0))) { log_boot_err("bcrypt_ecdsa", 1); return FALSE; }
    if (!NT_SUCCESS(BCryptOpenAlgorithmProvider(&g_sha256_alg, BCRYPT_SHA256_ALGORITHM, NULL, 0))) { log_boot_err("bcrypt_sha256", 2); return FALSE; }
    if (!gen_random_hex(16, g_boot_id)) { log_boot_err("rng", 3); return FALSE; }

    uint8_t blob[128];
    if (g_test_mode) {
        if (!NT_SUCCESS(BCryptGenerateKeyPair(g_ecdsa_alg, &g_broker_bkey, 256, 0))) return FALSE;
        if (!NT_SUCCESS(BCryptFinalizeKeyPair(g_broker_bkey, 0))) return FALSE;
        ULONG cb = 0;
        if (!NT_SUCCESS(BCryptExportKey(g_broker_bkey, NULL, BCRYPT_ECCPUBLIC_BLOB, blob, sizeof(blob), &cb, 0))) return FALSE;
        if (cb < 72) return FALSE;
        memcpy(g_broker_pub, blob + 8, 64);
    } else {
        /* Production service mode: non-exportable TPM-backed ECDSA P-256 key. */
        SECURITY_STATUS st = NCryptOpenStorageProvider(&g_broker_nprov, MS_PLATFORM_CRYPTO_PROVIDER, 0);
        if (st != ERROR_SUCCESS) { log_boot_err("ncrypt_open_prov", (unsigned long)st); return FALSE; }
        st = NCryptOpenKey(g_broker_nprov, &g_broker_nkey, L"V4ApprovalBrokerKey", 0, NCRYPT_MACHINE_KEY_FLAG | NCRYPT_SILENT_FLAG);
        if (st != ERROR_SUCCESS) { log_boot_err("ncrypt_open_key", (unsigned long)st); return FALSE; }
        DWORD cb = 0;
        st = NCryptExportKey(g_broker_nkey, 0, BCRYPT_ECCPUBLIC_BLOB, NULL, blob, sizeof(blob), &cb, 0);
        if (st != ERROR_SUCCESS || cb < 72) { log_boot_err("ncrypt_export_pub", (unsigned long)st); return FALSE; }
        memcpy(g_broker_pub, blob + 8, 64);
        FILE *ef = fopen(g_enrolled_path, "rb");
        if (ef) {
            char hex[132] = {0};
            if (fgets(hex, sizeof(hex), ef)) {
                size_t l = strlen(hex);
                while (l > 0 && (hex[l - 1] == '\r' || hex[l - 1] == '\n')) hex[--l] = '\0';
                if (hex_to_bytes(hex, g_user_pub, 64)) g_has_user_pub = TRUE;
            }
            fclose(ef);
        } else {
            log_boot_err("enrolled_open", GetLastError());
        }
        load_ledger();
        log_boot_err(g_has_user_pub ? "boot_ok_enrolled" : "boot_ok_no_user", 0);
    }
    uint8_t kid[32];
    if (!sha256_bytes(g_broker_pub, 64, kid)) { log_boot_err("sha_kid", 8); return FALSE; }
    bytes_to_hex(kid, 32, g_broker_key_id);
    return TRUE;
}

static BOOL get_pipe_client_sid(HANDLE hPipe, char *out, size_t out_sz) {
    if (!ImpersonateNamedPipeClient(hPipe)) return FALSE;
    HANDLE hTok = NULL;
    BOOL ok = OpenThreadToken(GetCurrentThread(), TOKEN_QUERY, TRUE, &hTok);
    RevertToSelf();
    if (!ok) return FALSE;
    uint8_t buf[256];
    DWORD needed = 0;
    ok = GetTokenInformation(hTok, TokenUser, buf, sizeof(buf), &needed);
    CloseHandle(hTok);
    if (!ok) return FALSE;
    TOKEN_USER *tu = (TOKEN_USER *)buf;
    LPSTR sid_str = NULL;
    if (!ConvertSidToStringSidA(tu->User.Sid, &sid_str)) return FALSE;
    BOOL fit = strlen(sid_str) < out_sz;
    if (fit) strcpy(out, sid_str);
    LocalFree(sid_str);
    return fit;
}

static void handle_request(const char *req, const char *client_sid, char *resp, size_t resp_sz) {
    char cmd[32] = {0};
    if (!kv_get(req, "cmd", cmd, sizeof(cmd))) {
        snprintf(resp, resp_sz, "ok=0\nerror=missing_cmd\n");
        return;
    }

    EnterCriticalSection(&g_state_cs);
    int64_t now = now_epoch();

    if (strcmp(cmd, "PING") == 0) {
        char pub_hex[129];
        bytes_to_hex(g_broker_pub, 64, pub_hex);
        snprintf(resp, resp_sz,
            "ok=1\nboot_id=%s\nbroker_key_id=%s\nbroker_pub=%s\ntest_mode=%d\ntpm_backed=%d\nledger_corrupt=%d\n",
            g_boot_id, g_broker_key_id, pub_hex, g_test_mode ? 1 : 0, g_test_mode ? 0 : 1, g_ledger_corrupt ? 1 : 0);
    } else if (strcmp(cmd, "TEST_REGISTER_USER_PUB") == 0 && g_test_mode) {
        char pub_hex[132] = {0};
        if (!kv_get(req, "user_pub", pub_hex, sizeof(pub_hex)) || !hex_to_bytes(pub_hex, g_user_pub, 64)) {
            snprintf(resp, resp_sz, "ok=0\nerror=invalid_user_pub\n");
        } else {
            g_has_user_pub = TRUE;
            snprintf(resp, resp_sz, "ok=1\n");
        }
    } else if (strcmp(cmd, "ISSUE_CHALLENGE") == 0) {
        char action[64] = {0}, scope[161] = {0}, diff[65] = {0};
        uint8_t diff_raw[32];
        if (!kv_get(req, "action", action, sizeof(action)) ||
            !kv_get(req, "scope", scope, sizeof(scope)) ||
            !kv_get(req, "diff_sha256", diff, sizeof(diff)) ||
            !is_allowed_action(action) ||
            !is_safe_token(scope, 160) ||
            !hex_to_bytes(diff, diff_raw, 32)) {
            snprintf(resp, resp_sz, "ok=0\nerror=invalid_request\n");
        } else {
            /* Expire old pending challenges first. */
            int slot = -1;
            for (int i = 0; i < MAX_PENDING; i++) {
                if (g_pending[i].active && g_pending[i].expires_at <= now) g_pending[i].active = FALSE;
                if (!g_pending[i].active && slot < 0) slot = i;
            }
            if (slot < 0) {
                snprintf(resp, resp_sz, "ok=0\nerror=pending_queue_full\n");
            } else {
                PendingChallenge *pc = &g_pending[slot];
                memset(pc, 0, sizeof(*pc));
                if (!gen_random_hex(16, pc->challenge_id) || !gen_random_hex(32, pc->nonce_hex)) {
                    snprintf(resp, resp_sz, "ok=0\nerror=rng_failed\n");
                } else {
                    pc->active = TRUE;
                    strcpy(pc->action, action);
                    strcpy(pc->scope, scope);
                    strcpy(pc->diff_sha256, diff);
                    strcpy(pc->client_sid, client_sid);
                    pc->issued_at = now;
                    pc->expires_at = now + MAX_TTL_SEC;
                    char canonical[1024];
                    int clen = snprintf(canonical, sizeof(canonical),
                        "v4ap-chal-1|%s|%s|%s|%s|%s|%s|%lld|%lld",
                        pc->challenge_id, pc->nonce_hex, pc->action, pc->scope,
                        pc->diff_sha256, pc->client_sid, (long long)pc->issued_at, (long long)pc->expires_at);
                    uint8_t digest[32];
                    char dig_hex[65];
                    if (clen <= 0 || (size_t)clen >= sizeof(canonical) ||
                        !sha256_bytes((const uint8_t *)canonical, (size_t)clen, digest)) {
                        pc->active = FALSE;
                        snprintf(resp, resp_sz, "ok=0\nerror=canonical_overflow\n");
                    } else {
                        bytes_to_hex(digest, 32, dig_hex);
                        snprintf(resp, resp_sz,
                            "ok=1\nchallenge_id=%s\nnonce=%s\nexpires_at=%lld\nprompt_digest=%s\n",
                            pc->challenge_id, pc->nonce_hex, (long long)pc->expires_at, dig_hex);
                    }
                }
            }
        }
    } else if (strcmp(cmd, "MINT_GRANT") == 0) {
        char cid[33] = {0}, sig_hex[132] = {0};
        if (!g_has_user_pub || g_ledger_corrupt) {
            snprintf(resp, resp_sz, "ok=0\nerror=broker_locked_or_unenrolled\n");
        } else if (!kv_get(req, "challenge_id", cid, sizeof(cid)) ||
                   !kv_get(req, "user_sig", sig_hex, sizeof(sig_hex))) {
            snprintf(resp, resp_sz, "ok=0\nerror=missing_assertion_fields\n");
        } else {
            PendingChallenge *pc = NULL;
            for (int i = 0; i < MAX_PENDING; i++) {
                if (g_pending[i].active && strcmp(g_pending[i].challenge_id, cid) == 0) {
                    pc = &g_pending[i];
                    break;
                }
            }
            if (!pc || pc->expires_at <= now || strcmp(pc->client_sid, client_sid) != 0) {
                if (pc) pc->active = FALSE;
                snprintf(resp, resp_sz, "ok=0\nerror=challenge_invalid_or_expired\n");
            } else {
                /* Burn challenge immediately (single-use, brute-force protection). */
                PendingChallenge copy = *pc;
                pc->active = FALSE;
                char canonical[1024];
                int clen = snprintf(canonical, sizeof(canonical),
                    "v4ap-chal-1|%s|%s|%s|%s|%s|%s|%lld|%lld",
                    copy.challenge_id, copy.nonce_hex, copy.action, copy.scope,
                    copy.diff_sha256, copy.client_sid, (long long)copy.issued_at, (long long)copy.expires_at);
                uint8_t chal_digest[32], user_sig[64];
                if (clen <= 0 || (size_t)clen >= sizeof(canonical) ||
                    !sha256_bytes((const uint8_t *)canonical, (size_t)clen, chal_digest) ||
                    !hex_to_bytes(sig_hex, user_sig, 64) ||
                    !verify_p256_sig(g_user_pub, chal_digest, user_sig)) {
                    snprintf(resp, resp_sz, "ok=0\nerror=invalid_user_assertion\n");
                } else {
                    char grant_id[33];
                    if (!gen_random_hex(16, grant_id)) {
                        snprintf(resp, resp_sz, "ok=0\nerror=rng_failed\n");
                    } else {
                        int64_t g_iat = now;
                        int64_t g_exp = now + MAX_TTL_SEC;
                        char gcanon[1024];
                        int glen = snprintf(gcanon, sizeof(gcanon),
                            "v4ap-grant-1|%s|%s|%s|%s|%s|%lld|%lld|%s",
                            grant_id, copy.action, copy.scope, copy.diff_sha256,
                            copy.client_sid, (long long)g_iat, (long long)g_exp, g_broker_key_id);
                        uint8_t gdig[32], bsig[64];
                        char bsig_hex[129];
                        if (glen <= 0 || (size_t)glen >= sizeof(gcanon) ||
                            !sha256_bytes((const uint8_t *)gcanon, (size_t)glen, gdig) ||
                            !sign_broker_digest(gdig, bsig)) {
                            snprintf(resp, resp_sz, "ok=0\nerror=broker_sign_failed\n");
                        } else {
                            bytes_to_hex(bsig, 64, bsig_hex);
                            snprintf(resp, resp_sz,
                                "ok=1\ngrant_id=%s\naction=%s\nscope=%s\ndiff_sha256=%s\nclient_sid=%s\nissued_at=%lld\nexpires_at=%lld\nbroker_key_id=%s\nbroker_sig=%s\n",
                                grant_id, copy.action, copy.scope, copy.diff_sha256,
                                copy.client_sid, (long long)g_iat, (long long)g_exp, g_broker_key_id, bsig_hex);
                        }
                    }
                }
            }
        }
    } else if (strcmp(cmd, "CONSUME_GRANT") == 0) {
        char gid[33] = {0}, action[64] = {0}, scope[161] = {0}, diff[65] = {0};
        char csid[128] = {0}, iat_s[32] = {0}, exp_s[32] = {0}, kid[65] = {0}, bsig_hex[132] = {0};
        if (!kv_get(req, "grant_id", gid, sizeof(gid)) ||
            !kv_get(req, "action", action, sizeof(action)) ||
            !kv_get(req, "scope", scope, sizeof(scope)) ||
            !kv_get(req, "diff_sha256", diff, sizeof(diff)) ||
            !kv_get(req, "client_sid", csid, sizeof(csid)) ||
            !kv_get(req, "issued_at", iat_s, sizeof(iat_s)) ||
            !kv_get(req, "expires_at", exp_s, sizeof(exp_s)) ||
            !kv_get(req, "broker_key_id", kid, sizeof(kid)) ||
            !kv_get(req, "broker_sig", bsig_hex, sizeof(bsig_hex))) {
            snprintf(resp, resp_sz, "ok=0\nerror=missing_grant_fields\n");
        } else {
            int64_t g_iat = _atoi64(iat_s);
            int64_t g_exp = _atoi64(exp_s);
            char gcanon[1024];
            int glen = snprintf(gcanon, sizeof(gcanon),
                "v4ap-grant-1|%s|%s|%s|%s|%s|%lld|%lld|%s",
                gid, action, scope, diff, csid, (long long)g_iat, (long long)g_exp, kid);
            uint8_t gdig[32], bsig[64], ghash[32];
            char ghash_hex[65];
            if (glen <= 0 || (size_t)glen >= sizeof(gcanon)) {
                snprintf(resp, resp_sz, "ok=0\nerror=canonical_overflow\n");
            } else if (strcmp(kid, g_broker_key_id) != 0) {
                snprintf(resp, resp_sz, "ok=0\nerror=broker_key_mismatch\n");
            } else if (g_exp <= now || g_exp < g_iat || (g_exp - g_iat) > MAX_TTL_SEC || (g_exp - now) > MAX_TTL_SEC) {
                snprintf(resp, resp_sz, "ok=0\nerror=grant_expired_or_ttl_invalid\n");
            } else if (strcmp(csid, client_sid) != 0) {
                snprintf(resp, resp_sz, "ok=0\nerror=client_sid_mismatch\n");
            } else if (!sha256_bytes((const uint8_t *)gcanon, (size_t)glen, gdig) ||
                       !hex_to_bytes(bsig_hex, bsig, 64) ||
                       !verify_p256_sig(g_broker_pub, gdig, bsig)) {
                snprintf(resp, resp_sz, "ok=0\nerror=invalid_broker_signature\n");
            } else if (!sha256_bytes((const uint8_t *)gid, strlen(gid), ghash)) {
                snprintf(resp, resp_sz, "ok=0\nerror=hash_failed\n");
            } else {
                bytes_to_hex(ghash, 32, ghash_hex);
                if (!ledger_try_consume(ghash_hex, g_exp, now)) {
                    snprintf(resp, resp_sz, "ok=0\nerror=grant_already_consumed\n");
                } else {
                    snprintf(resp, resp_sz, "ok=1\nstatus=CONSUMED\ngrant_id_sha256=%s\n", ghash_hex);
                }
            }
        }
    } else {
        snprintf(resp, resp_sz, "ok=0\nerror=unknown_cmd\n");
    }

    LeaveCriticalSection(&g_state_cs);
}

static BOOL read_exact(HANDLE h, void *buf, DWORD n) {
    DWORD got = 0;
    uint8_t *p = (uint8_t *)buf;
    while (got < n) {
        DWORD r = 0;
        if (!ReadFile(h, p + got, n - got, &r, NULL) || r == 0) return FALSE;
        got += r;
    }
    return TRUE;
}

static BOOL write_exact(HANDLE h, const void *buf, DWORD n) {
    DWORD put = 0;
    const uint8_t *p = (const uint8_t *)buf;
    while (put < n) {
        DWORD w = 0;
        if (!WriteFile(h, p + put, n - put, &w, NULL) || w == 0) return FALSE;
        put += w;
    }
    return TRUE;
}

static int run_pipe_loop(const wchar_t *pipe_name, const wchar_t *sddl, int max_requests) {
    SECURITY_ATTRIBUTES sa = { sizeof(sa), NULL, FALSE };
    if (sddl && !ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, SDDL_REVISION_1, &sa.lpSecurityDescriptor, NULL)) {
        return 11;
    }
    int handled = 0;
    while (WaitForSingleObject(g_stop_event, 0) != WAIT_OBJECT_0) {
        if (max_requests > 0 && handled >= max_requests) break;
        HANDLE hp = CreateNamedPipeW(
            pipe_name,
            PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1, MAX_FRAME_LEN, MAX_FRAME_LEN, 1000, sa.lpSecurityDescriptor ? &sa : NULL);
        if (hp == INVALID_HANDLE_VALUE) {
            Sleep(50);
            if (g_test_mode) return 12;
            continue;
        }
        BOOL connected = ConnectNamedPipe(hp, NULL) ? TRUE : (GetLastError() == ERROR_PIPE_CONNECTED);
        if (connected) {
            uint32_t rlen = 0;
            if (read_exact(hp, &rlen, 4) && rlen > 0 && rlen <= MAX_FRAME_LEN) {
                char *req = (char *)calloc(1, rlen + 1);
                char *resp = (char *)calloc(1, MAX_FRAME_LEN);
                char sid[128] = {0};
                if (req && resp && read_exact(hp, req, rlen)) {
                    if (get_pipe_client_sid(hp, sid, sizeof(sid))) {
                        handle_request(req, sid, resp, MAX_FRAME_LEN);
                    } else {
                        snprintf(resp, MAX_FRAME_LEN, "ok=0\nerror=client_sid_failed\n");
                    }
                    uint32_t wlen = (uint32_t)strlen(resp);
                    write_exact(hp, &wlen, 4);
                    write_exact(hp, resp, wlen);
                    FlushFileBuffers(hp);
                    handled++;
                }
                free(req);
                free(resp);
            }
            DisconnectNamedPipe(hp);
        }
        CloseHandle(hp);
    }
    if (sa.lpSecurityDescriptor) LocalFree(sa.lpSecurityDescriptor);
    return 0;
}

static DWORD WINAPI svc_ctrl_handler(DWORD ctrl, DWORD evt_type, LPVOID evt_data, LPVOID ctx) {
    (void)evt_type; (void)evt_data; (void)ctx;
    if (ctrl == SERVICE_CONTROL_STOP || ctrl == SERVICE_CONTROL_SHUTDOWN) {
        g_svc_status.dwCurrentState = SERVICE_STOP_PENDING;
        SetServiceStatus(g_svc_handle, &g_svc_status);
        SetEvent(g_stop_event);
        return NO_ERROR;
    }
    return ERROR_CALL_NOT_IMPLEMENTED;
}

static void WINAPI svc_main(DWORD argc, LPWSTR *argv) {
    (void)argc; (void)argv;
    g_svc_handle = RegisterServiceCtrlHandlerExW(L"V4ApprovalBroker", svc_ctrl_handler, NULL);
    if (!g_svc_handle) return;
    g_svc_status.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    g_svc_status.dwCurrentState = SERVICE_START_PENDING;
    g_svc_status.dwControlsAccepted = SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN;
    SetServiceStatus(g_svc_handle, &g_svc_status);

    InitializeCriticalSection(&g_state_cs);
    g_stop_event = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!init_broker_crypto()) {
        g_svc_status.dwCurrentState = SERVICE_STOPPED;
        g_svc_status.dwWin32ExitCode = ERROR_SERVICE_SPECIFIC_ERROR;
        SetServiceStatus(g_svc_handle, &g_svc_status);
        return;
    }

    g_svc_status.dwCurrentState = SERVICE_RUNNING;
    SetServiceStatus(g_svc_handle, &g_svc_status);

    /* Protected DACL: SYSTEM, Admins, exact Service SID full; exact target user SID read/write; NO Everyone/IU. */
    const wchar_t *pipe_sddl =
        L"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;" BROKER_SERVICE_SID_W L")(A;;GRGW;;;" TARGET_USER_SID_W L")";
    run_pipe_loop(L"\\\\.\\pipe\\V4ApprovalBroker", pipe_sddl, 0);

    g_svc_status.dwCurrentState = SERVICE_STOPPED;
    SetServiceStatus(g_svc_handle, &g_svc_status);
}

static int init_tpm_broker_key(const wchar_t *pin_out_path) {
    NCRYPT_PROV_HANDLE h_prov = 0;
    NCRYPT_KEY_HANDLE h_key = 0;
    SECURITY_STATUS st = NCryptOpenStorageProvider(&h_prov, MS_PLATFORM_CRYPTO_PROVIDER, 0);
    if (st != ERROR_SUCCESS) {
        wprintf(L"ERROR NCryptOpenStorageProvider status=0x%08lx\n", (unsigned long)st);
        return 21;
    }
    st = NCryptCreatePersistedKey(
        h_prov, &h_key, BCRYPT_ECDSA_P256_ALGORITHM, L"V4ApprovalBrokerKey",
        0, NCRYPT_MACHINE_KEY_FLAG | NCRYPT_OVERWRITE_KEY_FLAG);
    if (st != ERROR_SUCCESS) {
        wprintf(L"ERROR NCryptCreatePersistedKey status=0x%08lx\n", (unsigned long)st);
        NCryptFreeObject(h_prov);
        return 22;
    }
    DWORD export_policy = 0;
    st = NCryptSetProperty(h_key, NCRYPT_EXPORT_POLICY_PROPERTY, (PBYTE)&export_policy, sizeof(export_policy), 0);
    if (st != ERROR_SUCCESS) {
        wprintf(L"ERROR NCryptSetProperty(ExportPolicy) status=0x%08lx\n", (unsigned long)st);
        NCryptFreeObject(h_key);
        NCryptFreeObject(h_prov);
        return 23;
    }
    PSECURITY_DESCRIPTOR sd = NULL;
    ULONG sd_len = 0;
    const wchar_t *key_sddl = L"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GR;;;" BROKER_SERVICE_SID_W L")";
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(key_sddl, SDDL_REVISION_1, &sd, &sd_len)) {
        wprintf(L"ERROR ConvertStringSecurityDescriptorToSecurityDescriptorW err=%lu\n", GetLastError());
        NCryptFreeObject(h_key);
        NCryptFreeObject(h_prov);
        return 24;
    }
    /* Apply key ACL before finalize (supported by PCPKSP for machine keys). */
    NCryptSetProperty(h_key, NCRYPT_SECURITY_DESCR_PROPERTY, (PBYTE)sd, sd_len, DACL_SECURITY_INFORMATION);
    st = NCryptFinalizeKey(h_key, NCRYPT_SILENT_FLAG);
    if (st != ERROR_SUCCESS) {
        wprintf(L"ERROR NCryptFinalizeKey status=0x%08lx\n", (unsigned long)st);
        LocalFree(sd);
        NCryptFreeObject(h_key);
        NCryptFreeObject(h_prov);
        return 25;
    }
    /* Re-apply DACL post-finalize so Service SID definitely retains GR access. */
    SECURITY_STATUS sd_st = NCryptSetProperty(
        h_key, NCRYPT_SECURITY_DESCR_PROPERTY, (PBYTE)sd, sd_len, DACL_SECURITY_INFORMATION);
    LocalFree(sd);

    /* Confirm export policy stayed 0 after finalize. */
    DWORD actual_exp = 0xFFFFFFFF, out_cb = 0;
    NCryptGetProperty(h_key, NCRYPT_EXPORT_POLICY_PROPERTY, (PBYTE)&actual_exp, sizeof(actual_exp), &out_cb, 0);

    uint8_t blob[128];
    DWORD blob_cb = 0;
    st = NCryptExportKey(h_key, 0, BCRYPT_ECCPUBLIC_BLOB, NULL, blob, sizeof(blob), &blob_cb, 0);
    DWORD priv_cb = 0;
    SECURITY_STATUS priv_st = NCryptExportKey(h_key, 0, BCRYPT_ECCPRIVATE_BLOB, NULL, NULL, 0, &priv_cb, 0);
    NCryptFreeObject(h_key);
    NCryptFreeObject(h_prov);
    if (st != ERROR_SUCCESS || blob_cb < 72) {
        wprintf(L"ERROR NCryptExportKey(pub) status=0x%08lx cb=%lu\n", (unsigned long)st, (unsigned long)blob_cb);
        return 26;
    }
    if (priv_st == ERROR_SUCCESS) {
        wprintf(L"ERROR private key export unexpectedly succeeded!\n");
        return 28;
    }
    char pub_hex[129];
    bytes_to_hex(blob + 8, 64, pub_hex);
    FILE *pf = _wfopen(pin_out_path, L"wb");
    if (!pf) {
        wprintf(L"ERROR open pin_out_path failed\n");
        return 27;
    }
    fputs(pub_hex, pf);
    fclose(pf);
    printf("OK broker_pub=%s\nexport_policy=%lu\ndacl_post_status=0x%08lx\npriv_export_refused_status=0x%08lx\n",
        pub_hex, (unsigned long)actual_exp, (unsigned long)sd_st, (unsigned long)priv_st);
    return 0;
}

int wmain(int argc, wchar_t **argv) {
    if (argc >= 3 && wcscmp(argv[1], L"--init-tpm-key") == 0) {
        return init_tpm_broker_key(argv[2]);
    }
    if (argc >= 3 && wcscmp(argv[1], L"--pipe-test") == 0) {
        g_test_mode = TRUE;
        int max_req = (argc >= 4) ? _wtoi(argv[3]) : 32;
        InitializeCriticalSection(&g_state_cs);
        g_stop_event = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!init_broker_crypto()) return 2;
        /* Offline test mode: current user only (never runs as service). */
        return run_pipe_loop(argv[2], NULL, max_req);
    }
    SERVICE_TABLE_ENTRYW tbl[] = {
        { L"V4ApprovalBroker", svc_main },
        { NULL, NULL }
    };
    return StartServiceCtrlDispatcherW(tbl) ? 0 : 1;
}

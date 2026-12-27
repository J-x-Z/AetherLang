/* Test-only OpenSSL peer for stream.py on hosts without /dev/stdin.
 * Keys are disposable fixture bytes. Only public files and CMS records are
 * opened by name. Never publish partial plaintext on authentication failure. */
#include <stdio.h>
#include <string.h>
#include <openssl/cms.h>
#include <openssl/evp.h>
#include <openssl/x509v3.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static EVP_PKEY *input_key(void) {
    unsigned char buf[16385];
    const unsigned char *p = buf;
    size_t n = fread(buf, 1, sizeof(buf), stdin);
    EVP_PKEY *key = NULL;
    if (n && n < sizeof(buf) && !ferror(stdin))
        key = d2i_AutoPrivateKey(NULL, &p, (long)n);
    if (p != buf + n) {
        EVP_PKEY_free(key);
        key = NULL;
    }
    OPENSSL_cleanse(buf, sizeof(buf));
    return key;
}

static int extension(X509 *cert, int nid, const char *value) {
    X509_EXTENSION *ext = X509V3_EXT_conf_nid(NULL, NULL, nid, value);
    int ok = ext && X509_add_ext(cert, ext, -1) == 1;
    X509_EXTENSION_free(ext);
    return ok;
}

static int certificate(BIO *file, BIO *out) {
    EVP_PKEY *recipient = d2i_PUBKEY_bio(file, NULL);
    EVP_PKEY *issuer = EVP_PKEY_Q_keygen(NULL, NULL, "ED25519");
    X509 *cert = X509_new();
    X509_NAME *name = X509_NAME_new();
    int ok = recipient && EVP_PKEY_is_a(recipient, "ML-KEM-768") && issuer && cert && name &&
        X509_set_version(cert, 2) && ASN1_INTEGER_set(X509_get_serialNumber(cert), 1) &&
        X509_gmtime_adj(X509_getm_notBefore(cert), 0) &&
        X509_gmtime_adj(X509_getm_notAfter(cert), 86400) &&
        X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC,
            (const unsigned char *)"Disposable", -1, -1, 0) &&
        X509_set_subject_name(cert, name) && X509_set_issuer_name(cert, name) &&
        X509_set_pubkey(cert, recipient) &&
        extension(cert, NID_key_usage, "critical,keyEncipherment") &&
        extension(cert, NID_basic_constraints, "critical,CA:FALSE") &&
        X509_sign(cert, issuer, NULL) > 0 && X509_verify(cert, issuer) == 1 &&
        i2d_X509_bio(out, cert) == 1;
    X509_NAME_free(name);
    X509_free(cert);
    EVP_PKEY_free(issuer);
    EVP_PKEY_free(recipient);
    return ok;
}

static int sign_inventory(BIO *file, BIO *out) {
    unsigned char msg[4096], sig[64];
    size_t n = 0, len = sizeof(sig);
    EVP_PKEY *key = input_key();
    EVP_MD_CTX *ctx = EVP_MD_CTX_new();
    int ok = key && ctx && EVP_PKEY_is_a(key, "ED25519") &&
        BIO_read_ex(file, msg, sizeof(msg), &n) && n && n < sizeof(msg) && BIO_eof(file) &&
        EVP_DigestSignInit(ctx, NULL, NULL, NULL, key) == 1 &&
        EVP_DigestSign(ctx, sig, &len, msg, n) == 1 && len == sizeof(sig) &&
        BIO_write(out, sig, sizeof(sig)) == (int)sizeof(sig);
    EVP_MD_CTX_free(ctx);
    EVP_PKEY_free(key);
    return ok;
}

static int open_chunk(BIO *file, BIO *out) {
    EVP_PKEY *key = input_key();
    CMS_ContentInfo *doc = d2i_CMS_bio(file, NULL);
    int ok = key && EVP_PKEY_is_a(key, "ML-KEM-768") && doc &&
        CMS_decrypt(doc, key, NULL, NULL, out, CMS_BINARY) == 1;
    CMS_ContentInfo_free(doc);
    EVP_PKEY_free(key);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
#ifdef _WIN32
    if (_setmode(_fileno(stdin), _O_BINARY) < 0 ||
        _setmode(_fileno(stdout), _O_BINARY) < 0) return 3;
#endif
    BIO *file = BIO_new_file(argv[2], "rb"), *out = BIO_new(BIO_s_mem());
    int ok = 0;
    if (file && out) {
        if (!strcmp(argv[1], "cert")) ok = certificate(file, out);
        if (!strcmp(argv[1], "sign")) ok = sign_inventory(file, out);
        if (!strcmp(argv[1], "open")) ok = open_chunk(file, out);
    }
    char *p = NULL;
    long n = out ? BIO_get_mem_data(out, &p) : 0;
    ok = ok && n > 0 && n <= 1048576 && fwrite(p, 1, (size_t)n, stdout) == (size_t)n && fflush(stdout) == 0;
    if (n > 0) OPENSSL_cleanse(p, (size_t)n);
    BIO_free(file);
    BIO_free(out);
    return ok ? 0 : 1;
}

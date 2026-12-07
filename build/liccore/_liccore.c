/* _liccore — native license verification core for OLdownloader.
 *
 * Compiled to a .pyd so the response-signing key and the HMAC check never ship
 * as readable Python bytecode. Mirrors ol_downloader/platform/_liccore.py and,
 * byte for byte, the backend's app/interfaces/oldl.py and the Android
 * License.java canonical form.
 *
 * HMAC-SHA256 is done with the Windows CNG API (bcrypt), so there is no
 * bundled crypto implementation to get subtly wrong.
 *
 * Build (see build_liccore.py):
 *   gcc -shared -O2 -I<python-include> -o _liccore.pyd _liccore.c \
 *       -L<python-libs> -lpython3XX -lbcrypt
 */

#define PY_SSIZE_T_CLEAN
#define _WIN32_WINNT 0x0600
#include <Python.h>

#include <windows.h>
#include <bcrypt.h>
#include <stdlib.h>

/* Response-signing key (32 bytes), identical to the backend's
 * configs.license_sign_key / the XOR'd constant in _liccore.py. */
static const unsigned char SIGN_KEY[32] = {
    0x35, 0x2b, 0x74, 0xfb, 0x40, 0xc7, 0xa2, 0xb3,
    0xa6, 0x58, 0x43, 0x4f, 0x4c, 0x33, 0x21, 0xf1,
    0x60, 0x53, 0x3c, 0xb9, 0xff, 0xee, 0x72, 0x8b,
    0x2d, 0xb0, 0x4f, 0x98, 0xe8, 0xe5, 0x54, 0x8d,
};

static const char HEXDIGITS[] = "0123456789abcdef";

/* -- HMAC-SHA256 via CNG -------------------------------------------------- */

static int hmac_sha256(const unsigned char *key, ULONG key_len,
                       const unsigned char *data, ULONG data_len,
                       unsigned char out[32]) {
    BCRYPT_ALG_HANDLE alg = NULL;
    BCRYPT_HASH_HANDLE hash = NULL;
    PUCHAR obj = NULL;
    DWORD obj_len = 0, cb = 0;
    NTSTATUS st;
    int rc = -1;

    st = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL,
                                     BCRYPT_ALG_HANDLE_HMAC_FLAG);
    if (!BCRYPT_SUCCESS(st)) {
        return -1;
    }
    st = BCryptGetProperty(alg, BCRYPT_OBJECT_LENGTH, (PUCHAR)&obj_len,
                           sizeof(obj_len), &cb, 0);
    if (!BCRYPT_SUCCESS(st)) {
        goto done;
    }
    obj = (PUCHAR)malloc(obj_len);
    if (obj == NULL) {
        goto done;
    }
    st = BCryptCreateHash(alg, &hash, obj, obj_len, (PUCHAR)key, key_len, 0);
    if (!BCRYPT_SUCCESS(st)) {
        goto done;
    }
    st = BCryptHashData(hash, (PUCHAR)data, data_len, 0);
    if (!BCRYPT_SUCCESS(st)) {
        goto done;
    }
    st = BCryptFinishHash(hash, out, 32, 0);
    if (!BCRYPT_SUCCESS(st)) {
        goto done;
    }
    rc = 0;

done:
    if (hash != NULL) {
        BCryptDestroyHash(hash);
    }
    if (obj != NULL) {
        free(obj);
    }
    if (alg != NULL) {
        BCryptCloseAlgorithmProvider(alg, 0);
    }
    return rc;
}

/* -- canonical form (exact Python semantics) ------------------------------ */

static PyObject *dict_get(PyObject *data, const char *key) {
    return PyDict_GetItemString(data, key); /* borrowed, NULL when absent */
}

static PyObject *str_val(PyObject *obj) {
    if (obj == NULL) {
        return PyUnicode_FromString("");
    }
    return PyObject_Str(obj);
}

static PyObject *str_or_empty(PyObject *obj) {
    if (obj == NULL || obj == Py_None) {
        return PyUnicode_FromString("");
    }
    return PyObject_Str(obj);
}

static PyObject *int_str(PyObject *obj) {
    int truthy;
    PyObject *number, *text;
    if (obj == NULL) {
        return PyUnicode_FromString("0");
    }
    truthy = PyObject_IsTrue(obj);
    if (truthy < 0) {
        return NULL;
    }
    if (truthy == 0) {
        return PyUnicode_FromString("0");
    }
    number = PyNumber_Long(obj);
    if (number == NULL) {
        return NULL;
    }
    text = PyObject_Str(number);
    Py_DECREF(number);
    return text;
}

static PyObject *flag_str(PyObject *obj) {
    int truthy = (obj != NULL) ? PyObject_IsTrue(obj) : 0;
    if (truthy < 0) {
        return NULL;
    }
    return PyUnicode_FromString(truthy ? "1" : "0");
}

static PyObject *canonical_impl(PyObject *nonce, PyObject *data) {
    PyObject *parts, *sep, *joined;
    int i;

    if (!PyDict_Check(data)) {
        PyErr_SetString(PyExc_TypeError, "data must be a dict");
        return NULL;
    }
    parts = PyList_New(9);
    if (parts == NULL) {
        return NULL;
    }
    PyList_SET_ITEM(parts, 0, str_val(nonce));
    PyList_SET_ITEM(parts, 1, str_val(dict_get(data, "code")));
    PyList_SET_ITEM(parts, 2, flag_str(dict_get(data, "valid")));
    PyList_SET_ITEM(parts, 3, flag_str(dict_get(data, "device_ok")));
    PyList_SET_ITEM(parts, 4, int_str(dict_get(data, "max_devices")));
    PyList_SET_ITEM(parts, 5, int_str(dict_get(data, "bound_devices")));
    PyList_SET_ITEM(parts, 6, str_or_empty(dict_get(data, "message")));
    PyList_SET_ITEM(parts, 7, str_or_empty(dict_get(data, "product")));
    PyList_SET_ITEM(parts, 8, str_or_empty(dict_get(data, "device_name")));

    for (i = 0; i < 9; i++) {
        if (PyList_GET_ITEM(parts, i) == NULL) {
            Py_DECREF(parts);
            return NULL;
        }
    }
    sep = PyUnicode_FromString("|");
    if (sep == NULL) {
        Py_DECREF(parts);
        return NULL;
    }
    joined = PyUnicode_Join(sep, parts);
    Py_DECREF(sep);
    Py_DECREF(parts);
    return joined;
}

static int compute_sig_hex(PyObject *nonce, PyObject *data, char out[65]) {
    PyObject *canonical;
    const char *bytes;
    Py_ssize_t length;
    unsigned char digest[32];
    int i;

    canonical = canonical_impl(nonce, data);
    if (canonical == NULL) {
        return -1;
    }
    bytes = PyUnicode_AsUTF8AndSize(canonical, &length);
    if (bytes == NULL) {
        Py_DECREF(canonical);
        return -1;
    }
    if (hmac_sha256(SIGN_KEY, (ULONG)sizeof(SIGN_KEY),
                    (const unsigned char *)bytes, (ULONG)length, digest) != 0) {
        Py_DECREF(canonical);
        PyErr_SetString(PyExc_RuntimeError, "HMAC computation failed");
        return -1;
    }
    Py_DECREF(canonical);
    for (i = 0; i < 32; i++) {
        out[i * 2] = HEXDIGITS[digest[i] >> 4];
        out[i * 2 + 1] = HEXDIGITS[digest[i] & 0x0F];
    }
    out[64] = '\0';
    return 0;
}

/* -- module functions ----------------------------------------------------- */

static PyObject *py_canonical(PyObject *self, PyObject *args) {
    PyObject *nonce, *data;
    (void)self;
    if (!PyArg_ParseTuple(args, "OO", &nonce, &data)) {
        return NULL;
    }
    return canonical_impl(nonce, data);
}

static PyObject *py_sign(PyObject *self, PyObject *args) {
    PyObject *nonce, *data;
    char hex[65];
    (void)self;
    if (!PyArg_ParseTuple(args, "OO", &nonce, &data)) {
        return NULL;
    }
    if (compute_sig_hex(nonce, data, hex) != 0) {
        return NULL;
    }
    return PyUnicode_FromStringAndSize(hex, 64);
}

static PyObject *py_verify(PyObject *self, PyObject *args) {
    PyObject *nonce, *data, *sig;
    const char *provided;
    Py_ssize_t provided_len;
    char hex[65];
    unsigned char diff = 0;
    Py_ssize_t i;
    (void)self;

    if (!PyArg_ParseTuple(args, "OO", &nonce, &data)) {
        return NULL;
    }
    if (!PyDict_Check(data)) {
        Py_RETURN_FALSE;
    }
    sig = PyDict_GetItemString(data, "sig"); /* borrowed */
    if (sig == NULL || !PyUnicode_Check(sig)) {
        Py_RETURN_FALSE;
    }
    provided = PyUnicode_AsUTF8AndSize(sig, &provided_len);
    if (provided == NULL) {
        return NULL;
    }
    if (provided_len != 64) {
        Py_RETURN_FALSE;
    }
    if (compute_sig_hex(nonce, data, hex) != 0) {
        return NULL;
    }
    for (i = 0; i < 64; i++) {
        diff |= (unsigned char)provided[i] ^ (unsigned char)hex[i];
    }
    if (diff == 0) {
        Py_RETURN_TRUE;
    }
    Py_RETURN_FALSE;
}

static PyMethodDef MODULE_METHODS[] = {
    {"canonical", py_canonical, METH_VARARGS,
     "canonical(nonce, data) -> str: the signed canonical response string."},
    {"sign", py_sign, METH_VARARGS,
     "sign(nonce, data) -> str: hex HMAC-SHA256 of the canonical response."},
    {"verify", py_verify, METH_VARARGS,
     "verify(nonce, data) -> bool: True when data['sig'] authenticates it."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef MODULE_DEF = {
    PyModuleDef_HEAD_INIT,
    "_liccore",
    "Native license verification core.",
    -1,
    MODULE_METHODS,
    NULL, NULL, NULL, NULL,
};

PyMODINIT_FUNC PyInit__liccore(void) {
    return PyModule_Create(&MODULE_DEF);
}

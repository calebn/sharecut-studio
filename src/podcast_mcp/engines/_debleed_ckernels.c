/*
 * The numpy bodies are the reference (debleed_pair_frames.py, debleed_spectral.py): each double
 * here is built by the same operations in the same order. A complex128 is two doubles, real first.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

#ifdef _MSC_VER
#pragma fp_contract(off)
#endif

#define BANDS 24
#define NUM_GUARD 1e-12
#define COV_BINS 32

/* np.clip(x, -1, 1): NaN passes through. */
static double clip_unit(double x)
{
    return x < -1.0 ? -1.0 : (x > 1.0 ? 1.0 : x);
}

/* np.sum over BANDS contiguous doubles: numpy's pairwise order, eight partial sums. */
static double band_sum(const double *x)
{
    double r[8];
    int i, j;

    for (j = 0; j < 8; j++)
        r[j] = x[j];
    for (i = 8; i < BANDS; i += 8)
        for (j = 0; j < 8; j++)
            r[j] += x[i + j];
    /* numpy's sum starts from 0, so a row of -0.0 sums to +0.0. */
    return 0.0 + (((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7])));
}

static void correlate(const double *__restrict v, const double *__restrict p,
                      Py_ssize_t frames, Py_ssize_t w, double *__restrict out)
{
    Py_ssize_t i, k;
    int b;

    for (i = 0; i < frames; i++) {
        const double *vw = v + i * BANDS;
        const double *pw = p + i * BANDS;
        double mv[BANDS] = {0.0}, mp[BANDS] = {0.0}, num[BANDS] = {0.0};
        double vv[BANDS] = {0.0}, pv[BANDS] = {0.0}, weighted[BANDS];
        double w_sum;

        for (k = 0; k < w; k++)
            for (b = 0; b < BANDS; b++) {
                mv[b] += vw[k * BANDS + b];
                mp[b] += pw[k * BANDS + b];
            }
        for (b = 0; b < BANDS; b++) {
            mv[b] /= (double)w;
            mp[b] /= (double)w;
        }
        for (k = 0; k < w; k++)
            for (b = 0; b < BANDS; b++) {
                double a = vw[k * BANDS + b] - mv[b];
                double c = pw[k * BANDS + b] - mp[b];
                num[b] += a * c;
                vv[b] += a * a;
                pv[b] += c * c;
            }
        for (b = 0; b < BANDS; b++) {
            double product = vv[b] * pv[b];
            double floored = product > 0.0 || isnan(product) ? product : 0.0;
            weighted[b] = clip_unit(num[b] / (sqrt(floored) + NUM_GUARD)) * pv[b];
        }
        w_sum = band_sum(pv);
        out[i] = w_sum > NUM_GUARD ? clip_unit(band_sum(weighted) / w_sum) : 0.0;
    }
}

/* Sums over t of conj(x[t,f,i]) * x[t,f,j] and conj(x[t,f,i]) * y[t,f], in t order from +0.0.
 * Only j >= i is summed; the mirror is np.conj(...) + 0.0. */
static void normal_equations_sums(const double *__restrict x, const double *__restrict y,
                                  Py_ssize_t frames, Py_ssize_t bins, Py_ssize_t taps,
                                  double *__restrict cov, double *__restrict rhs)
{
    Py_ssize_t lo, hi, t, f, i, j;

    memset(cov, 0, (size_t)(bins * taps * taps) * 2 * sizeof(double));
    memset(rhs, 0, (size_t)(bins * taps) * 2 * sizeof(double));
    for (lo = 0; lo < bins; lo = hi) {
        hi = bins - lo > COV_BINS ? lo + COV_BINS : bins;
        for (t = 0; t < frames; t++)
            for (f = lo; f < hi; f++) {
                const double *row = x + (t * bins + f) * taps * 2;
                double yr = y[(t * bins + f) * 2], yi = y[(t * bins + f) * 2 + 1];
                double *c = cov + f * taps * taps * 2;
                double *r = rhs + f * taps * 2;

                for (i = 0; i < taps; i++) {
                    double ar = row[2 * i], ai = -row[2 * i + 1];

                    r[2 * i] += ar * yr - ai * yi;
                    r[2 * i + 1] += ar * yi + ai * yr;
                    for (j = i; j < taps; j++) {
                        double br = row[2 * j], bi = row[2 * j + 1];

                        c[2 * (i * taps + j)] += ar * br - ai * bi;
                        c[2 * (i * taps + j) + 1] += ar * bi + ai * br;
                    }
                }
            }
    }
    for (f = 0; f < bins; f++) {
        double *c = cov + f * taps * taps * 2;

        for (i = 0; i < taps; i++)
            for (j = i + 1; j < taps; j++) {
                c[2 * (j * taps + i)] = c[2 * (i * taps + j)] + 0.0;
                c[2 * (j * taps + i) + 1] = -c[2 * (i * taps + j) + 1] + 0.0;
            }
    }
}

/* np.maximum and np.minimum against a finite bound: a NaN passes through. */
static double at_least(double x, double low)
{
    return x >= low || isnan(x) ? x : low;
}

static double at_most(double x, double high)
{
    return x <= high || isnan(x) ? x : high;
}

/* prev holds bins doubles, edged bins + 2. */
static void gain_frames(const double *noise, const double *inst, const double *res,
                        Py_ssize_t frames, Py_ssize_t bins, double alpha, double min_gain,
                        int smooth, const double *k, double *__restrict out,
                        double *__restrict prev, double *__restrict edged)
{
    Py_ssize_t t, f;
    double *raw = edged + 1;

    memcpy(prev, res, (size_t)bins * sizeof(double));
    for (t = 0; t < frames; t++) {
        const double *nt = noise + t * bins, *it = inst + t * bins, *rt = res + t * bins;
        double *gt = out + t * bins;

        for (f = 0; f < bins; f++) {
            double xi = alpha * (prev[f] / nt[f]) + it[f];
            raw[f] = at_most(at_least(xi / (1.0 + xi), min_gain), 1.0);
        }
        if (smooth) {
            edged[0] = edged[1];
            edged[bins + 1] = edged[bins];
            for (f = 0; f < bins; f++)
                gt[f] = k[0] * edged[f] + k[1] * raw[f] + k[2] * edged[f + 2];
        } else {
            memcpy(gt, raw, (size_t)bins * sizeof(double));
        }
        for (f = 0; f < bins; f++)
            prev[f] = (gt[f] * gt[f]) * rt[f];
    }
}

typedef struct {
    int ndim;
    const char *format; /* "d" float64, "Zd" complex128 */
} Array;

static void release_buffers(Py_buffer *views, int count)
{
    while (count > 0)
        PyBuffer_Release(&views[--count]);
}

/* Whether two contiguous views share a byte. */
static int overlap(const Py_buffer *a, const Py_buffer *b)
{
    uintptr_t x = (uintptr_t)a->buf, y = (uintptr_t)b->buf;

    return a->len > 0 && b->len > 0 && x < y + (uintptr_t)b->len && y < x + (uintptr_t)a->len;
}

/* C-contiguous, aligned views of the objects. Those from inputs on are outputs: writable, and
 * sharing no memory with any other view, since the loops are restrict-qualified. */
static int get_buffers(PyObject *const *objects, const Array *arrays, int count, int inputs,
                       Py_buffer *views)
{
    int n, m;

    for (n = 0; n < count; n++) {
        Py_buffer *view = &views[n];
        Py_ssize_t size = arrays[n].format[0] == 'Z' ? 2 * sizeof(double) : sizeof(double);
        int flags = PyBUF_C_CONTIGUOUS | PyBUF_FORMAT | (n < inputs ? 0 : PyBUF_WRITABLE);

        if (PyObject_GetBuffer(objects[n], view, flags) < 0)
            break;
        if (view->ndim != arrays[n].ndim || view->itemsize != size || view->format == NULL ||
            strcmp(view->format, arrays[n].format) != 0 ||
            (uintptr_t)view->buf % sizeof(double) != 0) {
            PyBuffer_Release(view);
            PyErr_Format(PyExc_ValueError, "expected an aligned %d-D %s array", arrays[n].ndim,
                         size == sizeof(double) ? "float64" : "complex128");
            break;
        }
        if (n < inputs)
            continue;
        for (m = 0; m < n && !overlap(view, &views[m]); m++)
            ;
        if (m < n) {
            PyBuffer_Release(view);
            PyErr_SetString(PyExc_ValueError, "an output array overlaps another array");
            break;
        }
    }
    if (n == count)
        return 0;
    release_buffers(views, n);
    return -1;
}

static int same_shape(const Py_buffer *a, const Py_buffer *b)
{
    return a->ndim == b->ndim &&
           memcmp(a->shape, b->shape, (size_t)a->ndim * sizeof(Py_ssize_t)) == 0;
}

static PyObject *band_corr(PyObject *self, PyObject *args)
{
    static const Array arrays[] = {{2, "d"}, {2, "d"}, {1, "d"}};
    PyObject *o[3];
    Py_buffer b[3];
    Py_ssize_t w, frames;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOnO:band_corr", &o[0], &o[1], &w, &o[2]))
        return NULL;
    if (get_buffers(o, arrays, 3, 2, b) < 0)
        return NULL;

    frames = b[2].shape[0];
    if (w < 1 || w % 2 == 0 || b[0].shape[1] != BANDS || !same_shape(&b[0], &b[1]) ||
        b[0].shape[0] - frames != w - 1) {
        PyErr_SetString(PyExc_ValueError, "band_corr: shapes do not match an odd window");
    } else {
        Py_BEGIN_ALLOW_THREADS
        correlate(b[0].buf, b[1].buf, frames, w, b[2].buf);
        Py_END_ALLOW_THREADS
        result = Py_NewRef(Py_None);
    }

    release_buffers(b, 3);
    return result;
}

static PyObject *normal_equations(PyObject *self, PyObject *args)
{
    static const Array arrays[] = {{3, "Zd"}, {2, "Zd"}, {3, "Zd"}, {2, "Zd"}};
    PyObject *o[4];
    Py_buffer b[4];
    Py_ssize_t frames, bins, taps;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOOO:normal_equations", &o[0], &o[1], &o[2], &o[3]))
        return NULL;
    if (get_buffers(o, arrays, 4, 2, b) < 0)
        return NULL;

    frames = b[0].shape[0];
    bins = b[0].shape[1];
    taps = b[0].shape[2];
    if (b[1].shape[0] != frames || b[1].shape[1] != bins || b[2].shape[0] != bins ||
        b[2].shape[1] != taps || b[2].shape[2] != taps || b[3].shape[0] != bins ||
        b[3].shape[1] != taps) {
        PyErr_SetString(PyExc_ValueError, "normal_equations: shapes do not match");
    } else {
        Py_BEGIN_ALLOW_THREADS
        normal_equations_sums(b[0].buf, b[1].buf, frames, bins, taps, b[2].buf, b[3].buf);
        Py_END_ALLOW_THREADS
        result = Py_NewRef(Py_None);
    }

    release_buffers(b, 4);
    return result;
}

static PyObject *gain_recursion(PyObject *self, PyObject *args)
{
    static const Array arrays[] = {{2, "d"}, {2, "d"}, {2, "d"}, {1, "d"}, {2, "d"}};
    PyObject *o[5];
    Py_buffer b[5];
    Py_ssize_t frames, bins;
    double alpha, min_gain;
    double *scratch;
    int smooth;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOOddpOO:gain_recursion", &o[0], &o[1], &o[2], &alpha,
                          &min_gain, &smooth, &o[3], &o[4]))
        return NULL;
    if (get_buffers(o, arrays, 5, 4, b) < 0)
        return NULL;

    frames = b[0].shape[0];
    bins = b[0].shape[1];
    if (frames < 1 || bins < (smooth ? 3 : 1) || !same_shape(&b[0], &b[1]) ||
        !same_shape(&b[0], &b[2]) || !same_shape(&b[0], &b[4]) || b[3].shape[0] != 3) {
        PyErr_SetString(PyExc_ValueError, "gain_recursion: shapes do not match");
    } else if ((scratch = PyMem_Malloc((size_t)(2 * bins + 2) * sizeof(double))) == NULL) {
        PyErr_NoMemory();
    } else {
        Py_BEGIN_ALLOW_THREADS
        gain_frames(b[0].buf, b[1].buf, b[2].buf, frames, bins, alpha, min_gain, smooth,
                    b[3].buf, b[4].buf, scratch, scratch + bins);
        Py_END_ALLOW_THREADS
        PyMem_Free(scratch);
        result = Py_NewRef(Py_None);
    }

    release_buffers(b, 5);
    return result;
}

static PyMethodDef methods[] = {
    {"band_corr", band_corr, METH_VARARGS,
     "band_corr(vp, pp, window, out): correlate edge-padded (rows, 24) bands into out."},
    {"normal_equations", normal_equations, METH_VARARGS,
     "normal_equations(x, y, cov, rhs): fill the per-bin Wiener sums of x (t,f,k) and y (t,f)."},
    {"gain_recursion", gain_recursion, METH_VARARGS,
     "gain_recursion(noise, inst, res, alpha, min_gain, smooth, weights, out): fill (t,f) gains."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_debleed_ckernels", NULL, 0, methods, NULL, NULL, NULL, NULL,
};

PyMODINIT_FUNC PyInit__debleed_ckernels(void)
{
    return PyModuleDef_Init(&module);
}

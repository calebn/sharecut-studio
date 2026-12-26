/*
 * The numpy body in debleed_pair_frames.py is the reference: each double here is built by the
 * same operations in the same order.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>

#ifdef _MSC_VER
#pragma fp_contract(off)
#endif

#define BANDS 24
#define NUM_GUARD 1e-12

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

static int double_buffer(PyObject *object, Py_buffer *view, int ndim, int flags)
{
    if (PyObject_GetBuffer(object, view, PyBUF_C_CONTIGUOUS | PyBUF_FORMAT | flags) < 0)
        return -1;
    if (view->ndim != ndim || view->itemsize != sizeof(double) || view->format == NULL ||
        view->format[0] != 'd' || view->format[1] != '\0') {
        PyBuffer_Release(view);
        PyErr_Format(PyExc_ValueError, "expected a %d-D float64 array", ndim);
        return -1;
    }
    return 0;
}

static PyObject *band_corr(PyObject *self, PyObject *args)
{
    PyObject *v_obj, *p_obj, *out_obj;
    Py_buffer v, p, out;
    Py_ssize_t w, frames;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOnO:band_corr", &v_obj, &p_obj, &w, &out_obj))
        return NULL;
    if (double_buffer(v_obj, &v, 2, PyBUF_SIMPLE) < 0)
        return NULL;
    if (double_buffer(p_obj, &p, 2, PyBUF_SIMPLE) < 0)
        goto release_v;
    if (double_buffer(out_obj, &out, 1, PyBUF_WRITABLE) < 0)
        goto release_p;

    frames = out.shape[0];
    if (w < 1 || w % 2 == 0 || v.shape[1] != BANDS || p.shape[1] != BANDS ||
        v.shape[0] != p.shape[0] || v.shape[0] - frames != w - 1) {
        PyErr_SetString(PyExc_ValueError, "band_corr: shapes do not match an odd window");
    } else {
        Py_BEGIN_ALLOW_THREADS
        correlate(v.buf, p.buf, frames, w, out.buf);
        Py_END_ALLOW_THREADS
        result = Py_NewRef(Py_None);
    }

    PyBuffer_Release(&out);
release_p:
    PyBuffer_Release(&p);
release_v:
    PyBuffer_Release(&v);
    return result;
}

static PyMethodDef methods[] = {
    {"band_corr", band_corr, METH_VARARGS,
     "band_corr(vp, pp, window, out): correlate edge-padded (rows, 24) bands into out."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_debleed_ckernels", NULL, 0, methods, NULL, NULL, NULL, NULL,
};

PyMODINIT_FUNC PyInit__debleed_ckernels(void)
{
    return PyModuleDef_Init(&module);
}

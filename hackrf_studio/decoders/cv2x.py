"""5.9 GHz C-V2X receiver (LTE sidelink, 3GPP Release 14 mode 4 / PC5): smart traffic lights.

Roadside units at some traffic lights broadcast their state to all cars around in 1 ms bursts.
Every sender follows GPS time, so bursts sit on a common 1 ms grid: 13 SC-FDMA symbols and a
71 us pause.  Reading one takes these steps (clause numbers are 3GPP TS 36.211/212/213, v14.15):

* an energy gate over 2 MHz slices finds bursts of the right length; only those are worked on;
* the burst is resampled to 19.2 Msps (1280-point FFT, 15 kHz subcarriers); the cyclic prefix
  gives timing and the carrier error modulo 15 kHz;
* the control channel (PSCCH, 2 resource blocks) is found by its reference signal, which also
  gives the rest of the carrier error; its 32 bits (SCI format 1) say where the data is and
  how it is coded;
* the data channel (PSSCH, 2 blocks above it) is equalized, turbo-decoded, CRC checked;
* the MAC / RLC / PDCP headers are walked and split messages joined, and j2735.py reads the
  traffic message inside.

The usual pool layouts are tried (10 blocks per subchannel, control next to data, is the US
one).  Cars use the same channel; their messages are only counted (see roadside.py).

`modulate_subframe()` only makes test signals and the simulator's signals; the app never
transmits.
"""
from __future__ import annotations

import functools
import math

import numpy as np
from scipy import fft as _fft

from . import j2735
from .lte_tables import TBS, TURBO
from .rxqueue import QueuedReceiver

FS_IN = 20e6
FS = 19.2e6
N = 1280                                   # FFT size
SUB = 19200                                # samples per 1 ms subframe
_CP = [100 if l % 7 == 0 else 90 for l in range(14)]
_POS = np.concatenate([[0], np.cumsum([c + N for c in _CP])])[:14]      # start of each symbol's prefix
DMRS = (2, 5, 8, 11)                       # reference symbols (modes 3 and 4)
DATA = (0, 1, 3, 4, 6, 7, 9, 10, 12, 13)   # 13 is counted in the mapping but never sent
SCI_BITS = 32
POOLS = {100: [(10, 10), (5, 20), (20, 5)], 50: [(10, 5), (5, 10)]}      # (blocks per subchannel, subchannels)


# ======================================================================================
# Sequences and codes
# ======================================================================================
def gold(cinit: int, n: int) -> np.ndarray:
    """Pseudo-random sequence, TS 36.211 clause 7.2."""
    return _gold(cinit, n)[:n]


@functools.lru_cache(maxsize=256)
def _gold(cinit: int, n: int) -> np.ndarray:
    total = 1600 + n
    x1 = np.zeros(total + 31, np.uint8)
    x2 = np.zeros(total + 31, np.uint8)
    x1[0] = 1
    x2[:31] = [(cinit >> i) & 1 for i in range(31)]
    for i in range(0, total, 28):                       # 28 at a time: no term reaches into the same step
        m = min(28, total - i)
        x1[i + 31:i + 31 + m] = x1[i + 3:i + 3 + m] ^ x1[i:i + m]
        x2[i + 31:i + 31 + m] = x2[i + 3:i + 3 + m] ^ x2[i + 2:i + 2 + m] ^ x2[i + 1:i + 1 + m] ^ x2[i:i + m]
    return x1[1600:1600 + n] ^ x2[1600:1600 + n]


def crc(bits: np.ndarray, poly: int, k: int) -> int:
    """CRC of a bit array, first bit first, start value 0 (TS 36.212 clause 5.1.1)."""
    bits = np.asarray(bits, np.uint8)
    pad = -bits.size % 8
    data = np.packbits(np.concatenate([np.zeros(pad, np.uint8), bits])).tobytes()
    tab = _crc_table(poly, k)
    c, mask = 0, (1 << k) - 1
    for b in data:
        c = ((c << 8) & mask) ^ tab[(c >> (k - 8)) ^ b]
    return c


@functools.lru_cache(maxsize=None)
def _crc_table(poly: int, k: int) -> tuple:
    out = []
    for b in range(256):
        c = b << (k - 8)
        for _ in range(8):
            c = (c << 1) ^ (poly if c >> (k - 1) & 1 else 0)
        out.append(c & ((1 << k) - 1))
    return tuple(out)


CRC16, CRC24A, CRC24B = (0x1021, 16), (0x864CFB, 24), (0x800063, 24)


def _int_bits(v: int, k: int) -> np.ndarray:
    return np.array([(v >> (k - 1 - i)) & 1 for i in range(k)], np.uint8)


def _bits_int(b) -> int:
    v = 0
    for x in b:
        v = v << 1 | int(x)
    return v


# base sequence u = 8 for 24 subcarriers (TS 36.211 table 5.5.1.2-2)
_PHI_8 = np.array([-3, 1, 3, -3, 1, -1, -3, 3, -3, 3, -1, -1, -1, -1, 1, -3, -3, -3, 1, -3, -3, -3, 1, -3])
PSCCH_REF = np.exp(1j * np.pi / 4 * _PHI_8).astype(np.complex64)


@functools.lru_cache(maxsize=None)
def _largest_prime_below(m: int) -> int:
    return next(p for p in range(m - 1, 1, -1) if all(p % q for q in range(2, int(p ** 0.5) + 1)))


@functools.lru_cache(maxsize=512)
def _zc(u: int, m: int) -> np.ndarray:
    """Base sequence of m >= 36 subcarriers, group u (clause 5.5.1.1, no sequence hopping)."""
    nz = _largest_prime_below(m)
    q = int(nz * (u + 1) / 31 + 0.5)
    n = np.arange(m) % nz
    return np.exp(-1j * np.pi * ((q * n * (n + 1)) % (2 * nz)) / nz).astype(np.complex64)


def pssch_dmrs(nx: int, ssf: int, m: int) -> np.ndarray:
    """(4, m) reference symbols of the data channel (table 9.8-1, modes 3 and 4)."""
    c = gold(nx // 30, 8 * 40)
    shift = np.exp(2j * np.pi * ((nx // 2) % 8) / 12 * np.arange(m)).astype(np.complex64)
    out = []
    for i in range(4):
        ns = 2 * (2 * ssf + i // 2) + i % 2
        hop = int(np.dot(c[8 * ns:8 * ns + 8].astype(int), 1 << np.arange(8))) % 30
        u = (hop + (nx // 16) % 30) % 30
        w = -1 if nx % 2 and i % 2 else 1
        out.append(w * _zc(u, m) * shift)
    return np.array(out)


# ---- tail-biting convolutional code, rate 1/3, K = 7 (clause 5.1.3.1) ------------------
_G = (0o133, 0o171, 0o165)


def _conv_encode(bits: np.ndarray) -> np.ndarray:
    """-> (3, n)"""
    ext = np.concatenate([bits[-6:], bits]).astype(int)
    return np.array([sum(ext[6 - d:ext.size - d] for d in range(7) if g >> (6 - d) & 1) % 2 for g in _G], np.uint8)


def _conv_trellis():
    ns = np.arange(64)
    prev = np.array([(ns << 1 & 63) | b for b in (0, 1)])         # state = last six bits, newest on top
    bit = ns >> 5
    sign = np.empty((2, 64, 3), np.float32)
    for b in (0, 1):
        reg = (bit << 6) | prev[b]
        for j, g in enumerate(_G):
            par = np.array([bin(int(r) & g).count("1") & 1 for r in reg])
            sign[b, :, j] = 1 - 2 * par
    return prev, bit, sign


_CT = _conv_trellis()


def _tbcc_decode(llr: np.ndarray) -> np.ndarray:
    """llr (3, n), positive = 0.  Goes round the circle three times and keeps the middle."""
    prev, bit, sign = _CT
    n = llr.shape[1]
    m = np.zeros(64, np.float32)
    dec = np.empty((3 * n, 64), np.uint8)
    bm = np.einsum("bsj,jn->nbs", sign, llr)
    for t in range(3 * n):
        c = m[prev] + bm[t % n]
        d = c[1] > c[0]
        dec[t] = d
        m = np.where(d, c[1], c[0])
        m -= m.max()
    s = int(m.argmax())
    out = np.empty(3 * n, np.uint8)
    for t in range(3 * n - 1, -1, -1):
        out[t] = bit[s]
        s = int(prev[dec[t, s], s])
    return out[n:2 * n]


_PERM_CC = np.array([1, 17, 9, 25, 5, 21, 13, 29, 3, 19, 11, 27, 7, 23, 15, 31,
                     0, 16, 8, 24, 4, 20, 12, 28, 2, 18, 10, 26, 6, 22, 14, 30])
_PERM_TC = np.array([0, 16, 8, 24, 4, 20, 12, 28, 2, 18, 10, 26, 6, 22, 14, 30,
                     1, 17, 9, 25, 5, 21, 13, 29, 3, 19, 11, 27, 7, 23, 15, 31])


def _subblock(d: int, perm: np.ndarray) -> np.ndarray:
    """Read order of the sub-block interleaver; -1 marks a dummy bit."""
    r = -(-d // 32)
    y = np.concatenate([np.full(32 * r - d, -1), np.arange(d)]).reshape(r, 32)
    return y[:, perm].T.ravel()


@functools.lru_cache(maxsize=None)
def _cc_order(d: int) -> np.ndarray:
    v = _subblock(d, _PERM_CC)
    w = np.concatenate([np.where(v < 0, -1, v + i * d) for i in range(3)])
    return w[w >= 0]


@functools.lru_cache(maxsize=256)
def _tc_order(k: int, rv: int) -> np.ndarray:
    """Transmission order of the 3 x (k + 4) turbo-coded bits, once round the buffer (5.1.4.1)."""
    d = k + 4
    r = -(-d // 32)
    kp = 32 * r
    v0 = _subblock(d, _PERM_TC)
    j = np.arange(kp)
    src = (_PERM_TC[j // r] + 32 * (j % r) + 1) % kp - (kp - d)
    v2 = np.where(src < 0, -1, src)
    w = np.empty(3 * kp, int)
    w[:kp] = v0
    w[kp::2] = np.where(v0 < 0, -1, v0 + d)
    w[kp + 1::2] = np.where(v2 < 0, -1, v2 + 2 * d)
    k0 = r * (2 * -(-3 * kp // (8 * r)) * rv + 2)
    w = np.roll(w, -k0)
    return w[w >= 0]


# ---- turbo code (clause 5.1.3.2) ---------------------------------------------------------
@functools.lru_cache(maxsize=256)
def _qpp(k: int) -> np.ndarray:
    f1, f2 = TURBO[k]
    i = np.arange(k, dtype=np.int64)
    return (f1 * i + f2 * i * i) % k


def _rsc(u: np.ndarray):
    """-> parity bits, then the three tail (x, z) pairs."""
    s1 = s2 = s3 = 0
    z = np.empty(u.size, np.uint8)
    for i, b in enumerate(u.tolist()):
        a = b ^ s2 ^ s3
        z[i] = a ^ s1 ^ s3
        s1, s2, s3 = a, s1, s2
    tail = []
    for _ in range(3):
        x = s2 ^ s3
        tail.append((x, s1 ^ s3))
        s1, s2, s3 = 0, s1, s2
    return z, tail


def _turbo_encode(c: np.ndarray) -> np.ndarray:
    k = c.size
    z1, t1 = _rsc(c)
    z2, t2 = _rsc(c[_qpp(k)])
    d = np.empty((3, k + 4), np.uint8)
    d[:, :k] = c, z1, z2
    x, z, xp, zp = [p[0] for p in t1], [p[1] for p in t1], [p[0] for p in t2], [p[1] for p in t2]
    d[0, k:] = x[0], z[1], xp[0], zp[1]
    d[1, k:] = z[0], x[2], zp[0], xp[2]
    d[2, k:] = x[1], z[2], xp[1], zp[2]
    return d


def _turbo_trellis():
    nxt = np.empty((8, 2), int)
    par = np.empty((8, 2), int)
    for s in range(8):
        s1, s2, s3 = s >> 2, s >> 1 & 1, s & 1
        for u in (0, 1):
            a = u ^ s2 ^ s3
            par[s, u] = a ^ s1 ^ s3
            nxt[s, u] = a << 2 | s1 << 1 | s2
    into = [[(s, u) for s in range(8) for u in (0, 1) if nxt[s, u] == t] for t in range(8)]
    ps = np.array([[e[0] for e in into[t]] for t in range(8)]).T
    pu = np.array([[e[1] for e in into[t]] for t in range(8)]).T
    return nxt.T, (np.arange(2)[:, None] * 2 + par.T), ps, pu * 2 + par[ps, pu]


_NXT, _OUT, _PS, _PO = _turbo_trellis()        # _OUT / _PO: 2 * bit + parity


def _siso(ls, lp, tail, st):
    """Max-log MAP over windows run side by side; st holds the metrics at their edges from the last
    round.  ls, lp (steps, windows); -> new LLR of the bits."""
    n, w = ls.shape
    g = np.stack([ls + lp, ls - lp, lp - ls, -ls - lp], axis=-1) * 0.5         # (n, w, 4)
    a = np.empty((n, w, 8), np.float32)
    m = st["a"]
    ga, gb = g[:, :, _PO], g[:, :, _OUT]
    for i in range(n):
        a[i] = m
        m = (m[:, _PS] + ga[i]).max(axis=1)
        m -= m[:, :1]
    end_a = m
    m = st["b"]
    m[-1] = tail
    out = np.empty((n, w), np.float32)
    for i in range(n - 1, -1, -1):
        e = m[:, _NXT] + gb[i]                                # (w, 2, 8)
        t = (a[i][:, None, :] + e).max(axis=2)
        out[i] = t[:, 0] - t[:, 1]
        m = e.max(axis=1)
        m -= m[:, :1]
    st["a"][1:] = end_a[:-1]
    st["b"][:-1] = m[1:]
    return out


def _tail_metric(x, z) -> np.ndarray:
    """Backward metrics at the end of the data from the three termination steps."""
    m = np.full(8, -1e6, np.float32)
    m[0] = 0
    for i in (2, 1, 0):
        new = np.empty(8, np.float32)
        for s in range(8):
            u = (s >> 1 & 1) ^ (s & 1)                        # the input that feeds a zero in
            o = _OUT[u, s]
            new[s] = m[_NXT[u, s]] + 0.5 * ((x[i] if o < 2 else -x[i]) + (z[i] if o % 2 == 0 else -z[i]))
        m = new
    return m


def _turbo_decode(d: np.ndarray, k: int, check, iterations: int = 8) -> np.ndarray | None:
    """d (3, k + 4) LLRs, positive = 0.  check(bits) says when it's right; None if it never is."""
    n = next(v for v in range(min(32 if k <= 1024 else 64, k), k + 1) if k % v == 0)
    w = k // n
    pi = _qpp(k)
    sys, p1, p2 = d[:, :k].astype(np.float32)
    t = d[:, k:]
    tail1 = _tail_metric((t[0, 0], t[2, 0], t[1, 1]), (t[1, 0], t[0, 1], t[2, 1]))
    tail2 = _tail_metric((t[0, 2], t[2, 2], t[1, 3]), (t[1, 2], t[0, 3], t[2, 3]))

    def state():
        a = np.zeros((w, 8), np.float32)
        a[0, 1:] = -1e6
        return {"a": a, "b": np.zeros((w, 8), np.float32)}
    s1, s2 = state(), state()
    grid = lambda v: v.reshape(w, n).T
    flat = lambda v: v.T.ravel()
    sys2 = sys[pi]
    q1, q2 = grid(p1), grid(p2)
    la = np.zeros(k, np.float32)
    last = None
    for _ in range(iterations):
        l1 = sys + la
        ext = 0.75 * (flat(_siso(grid(l1), q1, tail1, s1)) - l1)
        l2 = sys2 + ext[pi]
        full = flat(_siso(grid(l2), q2, tail2, s2))
        la = np.empty(k, np.float32)
        la[pi] = 0.75 * (full - l2)
        bits = np.empty(k, np.uint8)
        bits[pi] = full < 0
        if check(bits):
            return bits
        if last is not None and np.array_equal(bits, last):
            break                                             # settled on something wrong
        last = bits
    return None


def _segments(b: int) -> list[int] | None:
    """Code block sizes for b bits including the block CRC (clause 5.1.2); None if fillers were needed."""
    sizes = sorted(TURBO)
    if b <= 6144:
        k = next(s for s in sizes if s >= b)
        return [k] if k == b else None
    c = -(-b // (6144 - 24))
    bp = b + 24 * c
    kp = next(s for s in sizes if c * s >= bp)
    km = sizes[sizes.index(kp) - 1]
    cm = (c * kp - bp) // (kp - km)
    return [km] * cm + [kp] * (c - cm) if cm * km + (c - cm) * kp == bp else None


def _block_lengths(g: int, qm: int, c: int) -> list[int]:
    gp = g // qm
    return [qm * (gp // c) if r <= c - gp % c - 1 else qm * -(-gp // c) for r in range(c)]


def _encode_tb(tb: np.ndarray, g: int, qm: int, rv: int) -> np.ndarray:
    b = np.concatenate([tb, _int_bits(crc(tb, *CRC24A), 24)])
    ks = _segments(b.size)
    out, i = [], 0
    for k, e in zip(ks, _block_lengths(g, qm, len(ks))):
        n = k if len(ks) == 1 else k - 24
        seg = b[i:i + n]
        i += n
        if len(ks) > 1:
            seg = np.concatenate([seg, _int_bits(crc(seg, *CRC24B), 24)])
        order = _tc_order(k, rv)
        out.append(_turbo_encode(seg).ravel()[order[np.arange(e) % order.size]])
    return np.concatenate(out)


def _decode_tb(llrs: list, tbs: int, qm: int) -> np.ndarray | None:
    """llrs: [(rv, llr)], one or both transmissions of the block, added together before decoding."""
    ks = _segments(tbs + 24)
    if ks is None:
        return None
    out, at = [], [0] * len(llrs)
    lengths = [_block_lengths(v.size, qm, len(ks)) for _rv, v in llrs]
    for r, k in enumerate(ks):
        d = np.zeros(3 * (k + 4), np.float32)
        for i, (rv, v) in enumerate(llrs):
            order, e = _tc_order(k, rv), lengths[i][r]
            np.add.at(d, order[np.arange(e) % order.size], v[at[i]:at[i] + e])
            at[i] += e
        poly = CRC24A if len(ks) == 1 else CRC24B
        bits = _turbo_decode(d.reshape(3, -1), k, lambda b: b.any() and crc(b, *poly) == 0)
        if bits is None:
            return None
        out.append(bits if len(ks) == 1 else bits[:-24])
    b = np.concatenate(out)
    return b[:-24] if crc(b, *CRC24A) == 0 else None


# ======================================================================================
# Control information
# ======================================================================================
def riv(l: int, start: int, n: int) -> int:
    return n * (l - 1) + start if l - 1 <= n // 2 else n * (n - l + 1) + n - 1 - start


@functools.lru_cache(maxsize=None)
def _riv_table(n: int) -> dict:
    return {riv(l, s, n): (l, s) for l in range(1, n + 1) for s in range(n - l + 1)}


def _riv_bits(n: int) -> int:
    return math.ceil(math.log2(n * (n + 1) / 2))


def pack_sci(sub: int, l: int, mcs: int, start: int = 0, gap: int = 0, retx: int = 0, priority: int = 0,
             reservation: int = 0) -> np.ndarray:
    k = _riv_bits(sub)
    b = np.concatenate([_int_bits(priority, 3), _int_bits(reservation, 4), _int_bits(riv(l, start, sub), k),
                        _int_bits(gap, 4), _int_bits(mcs, 5), _int_bits(retx, 1)])
    return np.concatenate([b, np.zeros(SCI_BITS - b.size, np.uint8)])


def unpack_sci(b: np.ndarray, sub: int) -> dict | None:
    k = _riv_bits(sub)
    f = [_bits_int(x) for x in np.split(b, np.cumsum([3, 4, k, 4, 5, 1]))]
    ls = _riv_table(sub).get(f[2])
    if ls is None or f[4] > 28 or f[6] >> 1:                  # the last reserved bit(s) may be used by Release 15
        return None
    return {"priority": f[0], "reservation": f[1], "l": ls[0], "start": ls[1], "gap": f[3], "mcs": f[4], "retx": f[5]}


def mcs_params(mcs: int) -> tuple[int, int]:
    """-> (bits per symbol, size index) from table 8.6.1-1; 64QAM entries are sent as 16QAM."""
    return (2, mcs) if mcs <= 10 else (4, mcs - 1) if mcs <= 20 else (4, mcs - 2)


@functools.lru_cache(maxsize=None)
def _fft_blocks(n: int) -> int:
    """Largest 2^a 3^b 5^c up to n."""
    def ok(v):
        for p in (2, 3, 5):
            while v % p == 0:
                v //= p
        return v == 1
    return next(v for v in range(n, 0, -1) if ok(v))


# ======================================================================================
# Modulation
# ======================================================================================
def _map(b: np.ndarray, qm: int) -> np.ndarray:
    s = 1.0 - 2.0 * b.reshape(-1, qm)
    if qm == 2:
        return (s[:, 0] + 1j * s[:, 1]) / math.sqrt(2)
    return (s[:, 0] * (2 - s[:, 2]) + 1j * s[:, 1] * (2 - s[:, 3])) / math.sqrt(10)


def _soft(z: np.ndarray, snr: float, qm: int) -> np.ndarray:
    """LLRs (positive = 0) of unit-power symbols at `snr`."""
    if qm == 2:
        k = 2 * math.sqrt(2) * snr
        return np.stack([k * z.real, k * z.imag], -1).reshape(z.shape[0], -1)
    a = 1 / math.sqrt(10)
    k = 4 * a * snr
    return np.stack([k * z.real, k * z.imag, k * (2 * a - np.abs(z.real)), k * (2 * a - np.abs(z.imag))],
                    -1).reshape(z.shape[0], -1)


def _interleave(e: np.ndarray, qm: int) -> np.ndarray:
    """Channel interleaver without control bits (5.2.2.8): written in rows of 10 symbols, read by column."""
    return e.reshape(-1, len(DATA), qm).transpose(1, 0, 2).ravel()


def _deinterleave(llr: np.ndarray, qm: int) -> np.ndarray:
    return llr.reshape(len(DATA), -1, qm).transpose(1, 0, 2).ravel()


def _put(grid, k0, bits, qm, ref):
    m = ref.shape[1]
    sym = _map(bits, qm).reshape(len(DATA), m)
    grid[list(DATA), k0:k0 + m] = np.fft.fft(sym, axis=1) / math.sqrt(m)
    grid[list(DMRS), k0:k0 + m] = ref


def modulate_subframe(payload: bytes, nrb: int = 100, pool: tuple = (10, 10), channel: int = 0, l: int = 2, mcs: int = 5,
                      ssf: int = 0, shift: int = 0, retx: int = 0, gap: int = 0, fs: float = FS_IN) -> np.ndarray:
    """One 1 ms transmission at 0 Hz, about unit power.  The payload is padded to the block size."""
    size, sub = pool
    k0 = 12 * channel * size
    blocks = _fft_blocks(l * size - 2)
    qm, itbs = mcs_params(mcs)
    tbs = int(TBS[itbs, blocks - 1])
    if len(payload) * 8 > tbs:
        raise ValueError(f"{len(payload)} bytes don't fit in {tbs // 8}")
    sci = pack_sci(sub, l, mcs, start=channel, gap=gap, retx=retx)
    nx = crc(sci, *CRC16)
    grid = np.zeros((14, 12 * nrb), complex)
    coded = _conv_encode(np.concatenate([sci, _int_bits(nx, 16)])).ravel()
    order = _cc_order(SCI_BITS + 16)
    e = coded[order[np.arange(480) % order.size]]
    ref = np.tile(PSCCH_REF * np.exp(2j * np.pi * shift / 12 * np.arange(24)), (4, 1))
    _put(grid, k0, _interleave(e, 2) ^ gold(510, 480), 2, ref)
    m = 12 * blocks
    g = len(DATA) * m * qm
    tb = np.unpackbits(np.frombuffer(payload.ljust(tbs // 8, b"\0"), np.uint8))
    e = _encode_tb(tb, g, qm, 2 * retx)
    _put(grid, k0 + 24, _interleave(e, qm) ^ gold(nx << 14 | ssf << 9 | 510, g), qm, pssch_dmrs(nx, ssf, m))
    grid[13] = 0
    bins = np.arange(12 * nrb) - 6 * nrb
    out = np.zeros(SUB, complex)
    for i in range(14):
        f = np.zeros(N, complex)
        f[bins % N] = grid[i]
        s = np.fft.ifft(f) * N
        t = np.arange(-_CP[i], N)
        out[_POS[i]:_POS[i] + t.size] = s[t % N] * np.exp(1j * np.pi * t / N)      # half a subcarrier up (5.6)
    out /= math.sqrt(24 + m)
    if fs == FS:
        return out.astype(np.complex64)
    if fs != FS_IN:
        raise ValueError("20 Msps only")
    pad = np.concatenate([np.zeros(480), out, np.zeros(480)])
    return _refit(pad, pad.size * 25 // 24)[500:500 + 20000].astype(np.complex64)


def _refit(x: np.ndarray, n: int) -> np.ndarray:
    """FFT resampling of a whole piece to n samples."""
    y = _fft.fft(x)
    k = min(n, x.size) // 2
    z = np.zeros(n, y.dtype)
    z[:k], z[-k:] = y[:k], y[-k:]
    return _fft.ifft(z) * (n / x.size)


# ======================================================================================
# Receiving one subframe
# ======================================================================================
def _grid(x: np.ndarray, start: int, f: float, nrb: int, extra: int = 0) -> np.ndarray:
    """(14, 12 nrb + 2 extra) subcarriers; f = carrier error in cycles/sample."""
    back = 40                                                  # take the window from inside the prefix
    t = np.arange(N) - back
    idx = start + (_POS + _CP)[:, None] + t[None, :]
    s = x[idx] * np.exp(-2j * np.pi * f * idx).astype(np.complex64) * np.exp(-1j * np.pi * t / N).astype(np.complex64)
    y = _fft.fft(s, axis=1)
    bins = np.arange(-extra, 12 * nrb + extra) - 6 * nrb
    return (y[:, bins % N] * np.exp(2j * np.pi * bins * back / N) / math.sqrt(N)).astype(np.complex64)


def _smooth(h: np.ndarray, w: int) -> np.ndarray:
    k = np.ones(w)
    norm = np.convolve(np.ones(h.shape[1]), k, "same")
    return np.array([np.convolve(r, k, "same") / norm for r in h])


def _demodulate(y: np.ndarray, ref: np.ndarray, qm: int) -> tuple[np.ndarray, float]:
    """y (14, m) subcarriers of one channel, ref (4, m) -> (LLRs of the 10 data symbols, snr)."""
    m = y.shape[1]
    h = y[list(DMRS)] * np.conj(ref)
    slope = np.angle(np.sum(h[:, 1:] * np.conj(h[:, :-1])))   # timing error
    ramp = np.exp(-1j * slope * np.arange(m))
    h, y = h * ramp, y * ramp
    w = 7
    hs = _smooth(h, w)
    nv = float(np.mean(np.abs(h - hs) ** 2)) / (1 - 1 / w) + 1e-12
    out = np.zeros((len(DATA), m * qm), np.float32)
    snr = []
    for i, l in enumerate(DATA[:-1]):
        j = min(max(sum(d <= l for d in DMRS) - 1, 0), 2)     # straight line through the two nearest
        a = (l - DMRS[j]) / 3.0
        g = hs[j] * (1 - a) + hs[j + 1] * a
        p = np.abs(g) ** 2
        z = np.fft.ifft(y[l] * np.conj(g) / (p + nv)) * math.sqrt(m)
        b = min(float(np.mean(p / (p + nv))), 0.9999)
        snr.append(b / (1 - b))
        out[i] = _soft(z[None, :] / b, b / (1 - b), qm)[0]
    return out, float(np.mean(snr))


def _find_pscch(g: np.ndarray, extra: int, nrb: int) -> tuple[int, list]:
    """Reference-signal search over 5-block steps and whole-subcarrier carrier errors.
    -> (error in subcarriers, [(score, first block, cyclic shift)])."""
    d = g[list(DMRS)]
    best: dict = {}
    for rb in range(0, nrb - 1, 5):
        for s in range(-10, 11):
            seg = d[:, extra + 12 * rb + s:extra + 12 * rb + s + 24]
            e = np.sum(np.abs(seg) ** 2)
            best[rb, s] = (seg, e)
    keys = list(best)
    seg = np.array([best[k][0] for k in keys])
    e = np.array([best[k][1] for k in keys])
    p = np.abs(np.fft.fft(seg * np.conj(PSCCH_REF), 48, axis=2)) ** 2
    p = p.sum(axis=1) / (24 * e[:, None] + 1e-20)
    near = np.array([12 * n + o for n in range(4) for o in (-2, -1, 0, 1, 2)]) % 48          # shifts 0, 3, 6, 9
    p = p[:, near]
    top = p.max(axis=1)
    i = int(top.argmax())
    if top[i] < 0.4:
        return 0, []
    s = keys[i][1]
    found = [(float(top[j]), keys[j][0], 3 * int(p[j].argmax() // 5)) for j in range(len(keys))
             if keys[j][1] == s and top[j] >= 0.4]
    return s, sorted(found, reverse=True)


def decode_subframe(x: np.ndarray, nrb: int, saved: dict | None = None) -> list[dict]:
    """x: 19.2 Msps piece with one subframe starting in its first ~70 us.
    -> one dict per control channel read: {"sci", "tb": bytes | None, "snr_db", "cfo_hz", ...}.
    `saved` keeps the soft bits of blocks that failed, to add their repeat to them."""
    reach = min(x.size - SUB, 1400)
    if reach < 1:
        return []
    c = np.conj(x[:-N]) * x[N:]
    cs = np.concatenate([[0], np.cumsum(c)])
    p = np.concatenate([[0], np.cumsum(np.abs(x) ** 2)])
    m = np.zeros(reach, complex)
    for l in range(13):
        a = _POS[l] + np.arange(reach)
        m += cs[a + _CP[l]] - cs[a]
    start = int(np.abs(m).argmax())
    energy = (p[start + _POS[13]] - p[start]) * sum(_CP[:13]) / _POS[13]
    if abs(m[start]) < 0.08 * energy:
        return []
    f = float(np.angle(-m[start])) / (2 * math.pi * N)             # minus: subcarriers sit at half steps
    s, found = _find_pscch(_grid(x, start, f, nrb, 12), 12, nrb)
    if not found:
        return []
    f += s / N
    g = _grid(x, start, f, nrb)
    out, used = [], set()
    for _score, rb, shift in found:
        k0 = 12 * rb
        if rb in used:
            continue
        ref = np.tile(PSCCH_REF * np.exp(2j * np.pi * shift / 12 * np.arange(24)), (4, 1))
        llr, snr = _demodulate(g[:, k0:k0 + 24], ref, 2)
        e = _deinterleave(llr.ravel() * (1.0 - 2.0 * gold(510, 480)), 2)
        d = np.zeros(144)
        np.add.at(d, _cc_order(48)[np.arange(480) % 144], e)
        bits = _tbcc_decode(d.reshape(3, 48).astype(np.float32))
        nx = _bits_int(bits[32:])
        if not bits.any() or crc(bits[:32], *CRC16) != nx:
            continue
        for size, sub in POOLS[nrb]:
            if rb % size:
                continue
            sci = unpack_sci(bits[:32], sub)
            if sci is None or rb // size + sci["l"] > sub:
                continue
            r = _data(g, k0 + 24, sci, size, nx, rb, saved)
            if r is not None:
                r.update(sci=sci, pool=(size, sub), rb=rb, nx=nx, cfo_hz=f * FS, start=start, control_snr_db=_db(snr))
                out.append(r)
                used.update(range(rb, rb + size * sci["l"]))
                break
    return out


def _db(v: float) -> float:
    return 10 * math.log10(max(v, 1e-9))


def _data(g, k0, sci, size, nx, rb, saved) -> dict | None:
    """The data channel a control channel points to; None if its reference signal isn't there."""
    blocks = _fft_blocks(sci["l"] * size - 2)
    m = 12 * blocks
    y = g[:, k0:k0 + m]
    d = y[list(DMRS)]
    best = (0.0, 0)
    for ssf in range(10):                                      # the subframe number isn't known: try all ten
        h = d * np.conj(pssch_dmrs(nx, ssf, m))
        v = float(np.sum(np.abs(np.sum(h[:, 1:] * np.conj(h[:, :-1]), axis=1))) / (np.sum(np.abs(h) ** 2) + 1e-20))
        if v > best[0]:
            best = (v, ssf)
    v, ssf = best
    if v < 0.25:
        return None
    qm, itbs = mcs_params(sci["mcs"])
    tbs = int(TBS[itbs, blocks - 1])
    llr, snr = _demodulate(y, pssch_dmrs(nx, ssf, m), qm)
    # the scrambling follows the same subframe number
    e = _deinterleave(llr.ravel() * (1.0 - 2.0 * gold(nx << 14 | ssf << 9 | 510, llr.size)), qm).astype(np.float32)
    rv = 2 * sci["retx"]
    tb = _decode_tb([(rv, e)], tbs, qm)
    if saved is not None and sci["gap"]:
        # the repeat comes `gap` subframes later, and its control bits name where the other copy was
        key = (sci["mcs"], sci["l"], sci["gap"], (ssf - sci["retx"] * sci["gap"]) % 10)
        if tb is None and sci["retx"] and key in saved:
            tb = _decode_tb([saved.pop(key), (rv, e)], tbs, qm)
        elif tb is None and not sci["retx"]:
            if len(saved) > 64:
                saved.pop(next(iter(saved)))
            saved[key] = (rv, e)
    return {"tb": None if tb is None else np.packbits(tb).tobytes(), "snr_db": _db(snr), "ssf": ssf}


# ======================================================================================
# MAC / RLC / PDCP
# ======================================================================================
def build_mac(sdu: bytes, src: int = 0x123456, sn: int = 0, fi: int = 0) -> bytes:
    """MAC PDU with one RLC piece (tests and simulator): `sdu` as PDCP non-IP data; fi marks pieces."""
    rlc = bytes([fi << 6 | (sn & 31)]) + sdu
    n = len(rlc)
    head = bytes([0x30]) + src.to_bytes(3, "big") + b"\x00\x00\x01"
    return head + bytes([0x21, 0x80 | n >> 8, n & 255, 0x1F]) + rlc


def split_mac(tb: bytes) -> tuple[int, list] | None:
    """-> (sender's layer-2 number, [(channel, RLC PDU)]) or None (TS 36.321 clause 6.1.6)."""
    v = tb[0] >> 4
    if v not in (1, 2, 3):
        return None
    i = 7 if v == 3 else 6
    subs = []
    while True:
        if i >= len(tb):
            return None
        lcid, more = tb[i] & 31, tb[i] >> 5 & 1
        i += 1
        if not more:
            subs.append((lcid, None))
            break
        if lcid == 31:
            subs.append((lcid, 0))
            continue
        if i + 1 >= len(tb):
            return None
        n, long = tb[i] & 127, tb[i] >> 7
        i += 1
        if long:
            n = n << 8 | tb[i]
            i += 1
        subs.append((lcid, n))
    out = []
    for lcid, n in subs:
        n = len(tb) - i if n is None else n
        if i + n > len(tb):
            return None
        if 1 <= lcid <= 10 and n:
            out.append((lcid, tb[i:i + n]))
        i += n
    return int.from_bytes(tb[1:4], "big"), out


class Reassembler:
    """Joins RLC pieces (unacknowledged mode, 5-bit numbers; TS 36.322 clause 6.2.1.3)."""

    def __init__(self):
        self.part: dict = {}

    def push(self, key, pdu: bytes) -> list[bytes]:
        fi, more, sn = pdu[0] >> 6, pdu[0] >> 5 & 1, pdu[0] & 31
        bits = _bits_of(pdu[1:]) if more else ""
        lens, i = [], 0
        while more:                                            # E(1) LI(11), padded to a whole byte
            if i + 12 > len(bits):
                return []
            more, n = int(bits[i]), int(bits[i + 1:i + 12], 2)
            lens.append(n)
            i += 12
        body = pdu[1 + (i + 7) // 8:]
        parts = []
        for n in lens:
            parts.append(body[:n])
            body = body[n:]
        parts.append(body)
        old = self.part.pop(key, None)
        out = []
        for j, p in enumerate(parts):
            starts = j > 0 or not fi & 2
            ends = j < len(parts) - 1 or not fi & 1
            if not starts:
                if old is None or old[0] != (sn - 1) % 32:
                    continue                                   # the piece before it was lost
                p = old[1] + p
            if ends:
                out.append(p)
            elif len(p) < 20000:
                if len(self.part) > 500:
                    self.part.clear()
                self.part[key] = (sn, p)
        return out


def _bits_of(b: bytes) -> str:
    return bin(int.from_bytes(b"\x01" + b[:60], "big"))[3:]


# ======================================================================================
# Receiver
# ======================================================================================
class Cv2xReceiver(QueuedReceiver):
    """engine.extra object at 20 Msps.  nrb 100 (20 MHz channel) or 50 (10 MHz); offset is the
    channel's centre minus the tuned frequency (recordings)."""

    THREAD_NAME = "cv2x"
    BIN = 200                                                  # 10 us
    BEFORE, PIECE = 700, 25000                                 # samples cut out around a burst
    MAX_QUEUE_BYTES = 160 << 20                                # 1 s

    def __init__(self, fs: float = FS_IN, nrb: int = 100, offset: float = 0.0, threaded: bool = True):
        if abs(fs - FS_IN) > 1:
            raise ValueError("Traffic lights need 20 Msps.")
        if abs(offset) + nrb * 0.09e6 > 10e6:
            raise ValueError("That channel isn't inside this recording.")
        super().__init__(fs, threaded)
        self.nrb, self.offset = nrb, offset
        half = nrb * 0.18e6 / 2
        n = nrb // 10                                          # 1.8 MHz slices
        f = np.fft.fftfreq(self.BIN, 1 / FS_IN) - offset
        k = np.floor((f + half) / (2 * half / n)).astype(int)
        self.slices = [np.flatnonzero(k == i) for i in range(n)]
        self.floor = None
        self.bursts = self.controls = self.blocks = self.failed = 0
        self._reset()
        self._start_thread()

    def _reset(self) -> None:
        self.buf = np.zeros(0, np.complex64)
        self.saved: dict = {}
        self.rlc = Reassembler()

    def _work(self, x: np.ndarray, wall: float) -> None:
        x = np.concatenate([self.buf, x - x.mean()])           # without the centre spike
        nb = x.size // self.BIN
        if nb < 260:
            self.buf = x
            return
        p = np.abs(_fft.fft(x[:nb * self.BIN].reshape(nb, self.BIN), axis=1)) ** 2
        p = np.stack([p[:, k].mean(axis=1) for k in self.slices])            # (slices, bins)
        q = np.percentile(p, 10, axis=1) * 1.25
        self.floor = q if self.floor is None else np.minimum(q, self.floor * 1.05)
        p[:, 1:-1] = (p[:, :-2] + p[:, 1:-1] + p[:, 2:]) / 3
        on = p > 1.9 * self.floor[:, None]
        starts = set()
        for row in on:
            e = np.diff(np.concatenate([[0], row.astype(np.int8), [0]]))
            for a, b in zip(np.flatnonzero(e == 1), np.flatnonzero(e == -1)):
                if 80 <= b - a <= 103 and a > 0:
                    starts.add(int(a))
        done = -1000
        last = (x.size - self.PIECE) // self.BIN
        carry = nb - 130                                       # a burst cut by the end starts after this
        for a in sorted(starts):
            if a - done < 40:                                  # the same subframe seen in another slice
                continue
            if a > last:
                carry = min(carry, a - 5)
                break
            done = a
            i = max(0, a * self.BIN - self.BEFORE)
            self._piece(x[i:i + self.PIECE], wall)
        # keep the tail; nothing before `done` + one subframe is looked at twice
        keep = max(carry, done + 60)
        self.buf = x[keep * self.BIN:].copy()

    def _piece(self, x: np.ndarray, wall: float) -> None:
        self.bursts += 1
        if self.offset:
            x = x * np.exp(-2j * np.pi * self.offset / FS_IN * np.arange(x.size)).astype(np.complex64)
        level = float(np.mean(np.abs(x[4000:16000]) ** 2))
        y = _fft.fft(x)
        k = int((self.nrb * 90e3 + 200e3) / FS_IN * x.size)    # the channel and room for the carrier error
        z = np.zeros(x.size * 24 // 25, np.complex64)
        z[:k], z[-k:] = y[:k], y[-k:]
        z = _fft.ifft(z).astype(np.complex64)
        out = []
        for r in decode_subframe(z, self.nrb, self.saved):
            self.controls += 1
            if r["tb"] is None:
                self.failed += 1
                continue
            self.blocks += 1
            for m in self._messages(r["tb"]):
                out.append({"time": wall, "message": m, "rssi_db": 10 * math.log10(level + 1e-20),
                            "snr_db": round(r["snr_db"], 1)})
        self._emit(out)

    def _messages(self, tb: bytes) -> list[dict]:
        got = split_mac(tb)
        if got is None:
            return j2735.find_messages(tb)
        src, pdus = got
        return [m for lcid, pdu in pdus for sdu in self.rlc.push((src, lcid), pdu) for m in j2735.find_messages(sdu)]

    def stats(self) -> dict:
        s = self.base_stats()
        s.update(bursts=self.bursts, controls=self.controls, blocks=self.blocks, failed=self.failed)
        return s

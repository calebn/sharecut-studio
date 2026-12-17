/** Signed-rate multi-track transport: varispeed at every |rate| != 1 (pitch follows speed, forward and reverse); pitch-preserving forward speed is decided in slice 2. */

export const MAX_ABS_RATE = 4;

export const CORE_DEFAULTS = Object.freeze({
  budgetBytes: 500 * 1024 * 1024,
  aheadSec: 120,
  behindSec: 30,
  needGridSec: 10,
  requestTtlSec: 2,
  xfadeSec: 0.005,
  layoutXfadeSec: 0.018,
  glideSec: 0.01,
  declickFrames: 64,
  tickQuanta: 8,
  primeTimeoutSec: 2,
});

const FAR = 1e15;

export function readCubic(y0, y1, y2, y3, t) {
  const c1 = 0.5 * (y2 - y0);
  const c2 = y0 - 2.5 * y1 + 2 * y2 - 0.5 * y3;
  const c3 = 0.5 * (y3 - y0) + 1.5 * (y1 - y2);
  return ((c3 * t + c2) * t + c1) * t + y1;
}

export function planWindow(pos, dir, aheadFrames, behindFrames, gridFrames) {
  const below = dir < 0 ? aheadFrames : behindFrames;
  const above = dir < 0 ? behindFrames : aheadFrames;
  const grid = gridFrames > 0 ? gridFrames : 1;
  return {
    lo: Math.floor((pos - below) / grid) * grid,
    hi: Math.ceil((pos + above) / grid) * grid,
  };
}

function framesOr(value, fallback) {
  return Number.isFinite(value) && value >= 0 ? value : fallback;
}

function sounding(state) {
  return state === "playing" || state === "stopping";
}

function layoutFadeWeight(pos, len) {
  return 0.5 * (1 - Math.cos((Math.PI * (pos + 1)) / (len + 1)));
}

function layoutMetrics(layout) {
  const seen = new Set();
  let count = 0;
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (const t of layout.tracks) {
    for (const s of t.segments) {
      const start = Math.round(s.startFrame);
      const end = Math.round(s.endFrame);
      if (seen.has(s.id) || end <= start) continue;
      seen.add(s.id);
      count++;
      if (start < minStart) minStart = start;
      if (end > maxEnd) maxEnd = end;
    }
  }
  return { count, span: count > 0 ? maxEnd - minStart : 0 };
}

function segsSpan(segs) {
  if (segs.length === 0) return 0;
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (const s of segs) {
    if (s.start < minStart) minStart = s.start;
    if (s.end > maxEnd) maxEnd = s.end;
  }
  return maxEnd - minStart;
}

function sameEnv(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
}

function glider(value) {
  return { value, target: value, step: 0, left: 0 };
}

function aim(g, target, frames) {
  g.target = target;
  g.left = frames > 0 ? frames : 0;
  g.step = (target - g.value) / (frames || 1);
  if (g.left === 0) g.value = target;
}

function stepGlide(g) {
  if (g.left === 0) return g.value;
  g.left--;
  g.value = g.left === 0 ? g.target : g.value + g.step;
  return g.value;
}

function lastAtOrBelow(n, below) {
  let lo = 0;
  let hi = n - 1;
  while (lo < hi) {
    const m = (lo + hi + 1) >> 1;
    if (below(m)) lo = m;
    else hi = m - 1;
  }
  return lo;
}

function envAt(seg, p) {
  const e = seg.env;
  const n = e.length >> 1;
  if (n === 0) return 1;
  if (p <= e[0]) return e[1];
  if (p >= e[2 * n - 2]) return e[2 * n - 1];
  let h = seg.envHint;
  if (h >= n - 1 || p < e[2 * h] || p >= e[2 * h + 2]) {
    h = lastAtOrBelow(n - 1, (m) => e[2 * m] <= p);
    seg.envHint = h;
  }
  const f0 = e[2 * h];
  const g0 = e[2 * h + 1];
  return g0 + ((p - f0) * (e[2 * h + 3] - g0)) / (e[2 * h + 2] - f0);
}

function gaps(spans, lo, hi) {
  const out = [];
  let at = lo;
  for (const w of spans) {
    if (w.start >= hi) break;
    if (w.end <= at) continue;
    if (w.start > at) out.push([at, w.start]);
    at = w.end;
  }
  if (at < hi) out.push([at, hi]);
  return out;
}

function findWindow(seg, idx) {
  const ws = seg.windows;
  if (ws.length === 0) return null;
  let w = ws[seg.hint] ?? ws[0];
  if (idx < w.start || idx >= w.end) {
    seg.hint = lastAtOrBelow(ws.length, (m) => ws[m].start <= idx);
    w = ws[seg.hint];
  }
  return idx >= w.start && idx < w.end ? w : null;
}

function makeTrack(id, gain) {
  return {
    id,
    gain: glider(Number.isFinite(gain) ? gain : 1),
    starved: false,
    last: new Float64Array(2),
    decay: new Float64Array(2),
    decayLeft: 0,
    recoverLeft: 0,
  };
}

export class SignedRateCore {
  constructor(opts) {
    const sr = opts.sampleRate;
    const d = CORE_DEFAULTS;
    const sec = (v, s) => framesOr(v, Math.round(s * sr));
    this.budgetBytes = framesOr(opts.budgetBytes, d.budgetBytes);
    this.xfadeFrames = sec(opts.xfadeFrames, d.xfadeSec);
    this.layoutXfadeFrames =
      opts.layoutXfadeFrames !== undefined
        ? framesOr(opts.layoutXfadeFrames, Math.round(d.layoutXfadeSec * sr))
        : opts.xfadeFrames === 0
          ? 0
          : Math.round(d.layoutXfadeSec * sr);
    this.glideFrames = sec(opts.glideFrames, d.glideSec);
    this.aheadFrames = sec(opts.aheadFrames, d.aheadSec);
    this.behindFrames = sec(opts.behindFrames, d.behindSec);
    this.gridFrames = sec(opts.gridFrames, d.needGridSec);
    this.primeTimeoutFrames = sec(opts.primeTimeoutFrames, d.primeTimeoutSec);
    this.requestTtlFrames = sec(opts.requestTtlFrames, d.requestTtlSec);
    this.declickFrames = d.declickFrames;
    this.bytes = 0;
    this.quantumPeaks = new Float32Array(2);
    this.state = "stopped";
    this.dir = 1;
    this.cur = { pos: 0, rate: 1, k: 1, dir: 1 };
    this.prev = { pos: 0, rate: 1, k: 1, dir: 1 };
    this._start = 0;
    this._end = Number.POSITIVE_INFINITY;
    this._tracks = [];
    this._segs = [];
    this._segById = new Map();
    this._master = glider(1);
    this._amp = glider(0);
    this._fadeLeft = 0;
    this._fadePos = 0;
    this._layoutTailL = new Float32Array(0);
    this._layoutTailR = new Float32Array(0);
    this._layoutTailAltL = new Float32Array(0);
    this._layoutTailAltR = new Float32Array(0);
    this._layoutFadeLen = 0;
    this._layoutFadeLeft = 0;
    this._layoutFadePos = 0;
    this._clampedFrom = null;
    this._hasLayout = false;
    this._pendingSeek = null;
    this._pendingRate = null;
    this._pendingEdge = null;
    this._dropped = [];
    this._requested = new Map();
    this._report = { starved: [], edge: null, evicted: [] };
    this._t = new Float64Array(2);
    this._v = new Float64Array(2);
    this._pv = new Float64Array(2);
    this._y = new Float64Array(8);
  }

  get position() {
    return this.cur.pos;
  }

  get rate() {
    return this.cur.rate;
  }

  get pending() {
    return this._pendingSeek !== null || this._pendingRate !== null;
  }

  _sameLayout(layout) {
    if (layout.tracks.length !== this._tracks.length) return false;
    const seen = new Set();
    for (let ti = 0; ti < layout.tracks.length; ti++) {
      const next = layout.tracks[ti];
      const prev = this._tracks[ti];
      if (next.id !== prev.id) return false;
      let si = 0;
      for (const s of next.segments) {
        const start = Math.round(s.startFrame);
        const end = Math.round(s.endFrame);
        if (seen.has(s.id) || end <= start) continue;
        seen.add(s.id);
        const old = prev.segs[si++];
        if (
          !old ||
          old.id !== s.id ||
          old.start !== start ||
          old.end !== end ||
          !sameEnv(old.env, s.env)
        )
          return false;
      }
      if (si !== prev.segs.length) return false;
    }
    return true;
  }

  _clearLayoutFade() {
    this._layoutFadeLen = 0;
    this._layoutFadeLeft = 0;
    this._layoutFadePos = 0;
  }

  _captureLayoutTail(frames) {
    if (this._layoutTailAltL.length < frames) {
      this._layoutTailAltL = new Float32Array(frames);
      this._layoutTailAltR = new Float32Array(frames);
    }
    const dstL = this._layoutTailAltL;
    const dstR = this._layoutTailAltR;
    const justFaded = this._fadeLeft > 0 && this._fadePos === 0;
    const snapCur =
      this._clampedFrom !== null
        ? { ...this._clampedFrom }
        : justFaded
          ? { ...this.prev }
          : { ...this.cur };
    const snapPrev = { ...this.prev };
    let fadeLeft = this._clampedFrom !== null || justFaded ? 0 : this._fadeLeft;
    const snapTracks = this._tracks.map((t) => ({
      id: t.id,
      segs: t.segs,
      gain: { ...t.gain },
      starved: t.starved,
      last: Float64Array.from(t.last),
      decay: Float64Array.from(t.decay),
      decayLeft: t.decayLeft,
      recoverLeft: t.recoverLeft,
    }));
    const oldTailL = this._layoutTailL;
    const oldTailR = this._layoutTailR;
    const oldLen = this._layoutFadeLen;
    let oldPos = this._layoutFadePos;
    let oldLeft = this._layoutFadeLeft;
    for (let j = 0; j < frames; j++) {
      const g = fadeLeft > 0 ? 1 - fadeLeft / this.xfadeFrames : 1;
      let sumL = 0;
      let sumR = 0;
      for (let ti = 0; ti < snapTracks.length; ti++) {
        this._trackFrame(snapTracks[ti], ti, g, null, snapCur, snapPrev);
        sumL += this._v[0];
        sumR += this._v[1];
      }
      if (oldLeft > 0) {
        const w = layoutFadeWeight(oldPos, oldLen);
        sumL = oldTailL[oldPos] * (1 - w) + sumL * w;
        sumR = oldTailR[oldPos] * (1 - w) + sumR * w;
        oldPos++;
        oldLeft--;
      }
      dstL[j] = Number.isFinite(sumL) ? sumL : 0;
      dstR[j] = Number.isFinite(sumR) ? sumR : 0;
      snapCur.pos += snapCur.rate;
      if (fadeLeft > 0) {
        snapPrev.pos += snapPrev.rate;
        fadeLeft--;
      }
    }
    this._layoutTailAltL = this._layoutTailL;
    this._layoutTailAltR = this._layoutTailR;
    this._layoutTailL = dstL;
    this._layoutTailR = dstR;
  }

  setLayout(layout, opts) {
    const hasSeek = opts?.seekFrame !== undefined;
    if (hasSeek && !Number.isFinite(opts.seekFrame))
      throw new RangeError("seek frame not finite");
    const clampedSeek = hasSeek ? this._clamp(opts.seekFrame) : 0;
    const nextMeta = layoutMetrics(layout);
    const oldSpan = segsSpan(this._segs);
    const boundsOk = this._end - this._start > 1;
    const same = this._sameLayout(layout);
    const effectivePos = (
      this._clampedFrom ??
      (this._fadeLeft > 0 && this._fadePos === 0 ? this.prev : this.cur)
    ).pos;
    const changed = !same || (hasSeek && clampedSeek !== effectivePos);
    const livePrev =
      this._hasLayout &&
      ((this._segs.length > 0 && oldSpan > 1) || this._layoutFadeLeft > 0);
    const liveNext = nextMeta.count > 0 && nextMeta.span > 1;
    const shouldFade =
      sounding(this.state) &&
      this.layoutXfadeFrames > 0 &&
      boundsOk &&
      livePrev &&
      liveNext &&
      changed;
    const reuseSameFrameTail =
      shouldFade && this._layoutFadeLeft > 0 && this._layoutFadePos === 0;
    if (shouldFade) {
      if (!reuseSameFrameTail) this._captureLayoutTail(this.layoutXfadeFrames);
      this._fadeLeft = 0;
      this._fadePos = 0;
      this._applyPending(false);
    } else if (!same || !sounding(this.state) || !liveNext) {
      this._clearLayoutFade();
    }
    this._clampedFrom = null;
    const old = this._segById;
    const byId = new Map();
    const req = new Map();
    const was = new Map(this._tracks.map((t) => [t.id, t]).reverse());
    this._segs = [];
    this._tracks = layout.tracks.map((t) => {
      const track = was.get(t.id) ?? makeTrack(t.id, t.gain);
      was.delete(t.id);
      track.segs = [];
      for (const { id, startFrame, endFrame, env } of t.segments) {
        const start = Math.round(startFrame);
        const end = Math.round(endFrame);
        if (byId.has(id) || end <= start) continue;
        const prior = old.get(id);
        const keep = prior?.start === start && prior?.end === end;
        if (keep && old.delete(id)) req.set(id, this._requested.get(id) ?? []);
        const windows = keep ? prior.windows : [];
        const seg = { id, start, end, env, envHint: 0, hint: 0, windows };
        byId.set(id, seg);
        this._segs.push(seg);
        track.segs.push(seg);
      }
      return track;
    });
    for (const seg of old.values())
      for (const w of seg.windows) {
        this.bytes -= w.bytes;
        this._dropped.push({ segmentId: seg.id, startFrame: w.start });
      }
    this._segById = byId;
    this._requested = req;
    this.quantumPeaks = new Float32Array(this._tracks.length * 2 + 2);
    this._hasLayout = true;
    if (hasSeek) {
      this._pendingEdge = null;
      if (this.state === "parked") this.state = "stopped";
      if (
        !shouldFade &&
        !(
          same &&
          sounding(this.state) &&
          this._fadeLeft > 0 &&
          this._fadePos > 0
        )
      ) {
        this._fadeLeft = 0;
        this._fadePos = 0;
        this._pendingSeek = clampedSeek;
        this._applyPending(false);
      } else {
        this._pendingSeek = null;
        this._setCursor(this.cur, clampedSeek, this.cur.rate);
      }
    }
    if (shouldFade && !reuseSameFrameTail) {
      this._layoutFadeLen = this.layoutXfadeFrames;
      this._layoutFadeLeft = this.layoutXfadeFrames;
      this._layoutFadePos = 0;
    }
  }

  load(w) {
    const res = { evicted: [], overBudget: false };
    const seg = this._segById.get(w.segmentId);
    const { channels: ch, startFrame: at } = w;
    if (!seg || ch.length === 0 || !Number.isInteger(at)) return res;
    const lo = Math.max(at, seg.start);
    const hi = Math.min(at + ch[0].length, seg.end);
    const nch = ch.length >= 2 ? 2 : 1;
    const added = gaps(seg.windows, lo, hi).map(([a, b]) => {
      this._unrequest(seg.id, a, b);
      const sub = (c) => c.subarray(a - at, b - at);
      const bytes = (b - a) * nch * 4;
      this.bytes += bytes;
      return { start: a, end: b, l: sub(ch[0]), r: sub(ch[nch - 1]), bytes };
    });
    seg.windows = seg.windows.concat(added).sort((x, y) => x.start - y.start);
    seg.hint = 0;
    while (added.length > 0 && this.bytes > this.budgetBytes) {
      const v = this._victim(added);
      res.overBudget = v === null;
      if (v === null) break;
      v.seg.windows.splice(v.index, 1);
      v.seg.hint = 0;
      this.bytes -= v.w.bytes;
      res.evicted.push({ segmentId: v.seg.id, startFrame: v.w.start });
    }
    return res;
  }

  _unrequest(id, a, b) {
    const rs = (this._requested.get(id) ?? []).flatMap((r) => [
      { ...r, end: Math.min(r.end, a) },
      { ...r, start: Math.max(r.start, b) },
    ]);
    const live = rs.filter((r) => r.start < r.end);
    this._requested.set(id, live);
  }

  _victim(protect) {
    const plan = this._plan();
    let best = null;
    let bestScore = -1;
    for (const seg of this._segs)
      seg.windows.forEach((w, index) => {
        const below = w.end <= plan.lo;
        const above = w.start >= plan.hi;
        if (protect.includes(w) || (!below && !above)) return;
        const dist = below ? plan.lo - w.end : w.start - plan.hi;
        const behind = this.dir >= 0 ? below : above;
        const score = behind ? FAR + dist : dist;
        if (score <= bestScore) return;
        bestScore = score;
        best = { seg, index, w };
      });
    return best;
  }

  _plan() {
    const { aheadFrames: a, behindFrames: b, gridFrames: g } = this;
    return planWindow(this.cur.pos, this.dir, a, b, g);
  }

  missing() {
    const plan = this._plan();
    const p = this.cur.pos;
    const s = Math.floor(p) + (this.dir >= 0 ? -1 : 3);
    const out = [];
    for (const seg of this._segs) {
      const lo = Math.max(plan.lo, seg.start);
      const hi = Math.min(plan.hi, seg.end);
      const below = gaps(seg.windows, lo, Math.min(hi, s));
      for (const [a, b] of below.concat(gaps(seg.windows, Math.max(lo, s), hi)))
        out.push({ segmentId: seg.id, lo: a, hi: b });
    }
    const key =
      this.dir >= 0
        ? (r) => (r.hi > p ? Math.max(0, r.lo - p) : FAR + p - r.hi)
        : (r) => (r.lo <= p ? Math.max(0, p - r.hi) : FAR + r.lo - p);
    return out.sort((a, b) => key(a) - key(b));
  }

  pendingNeeds(nowFrame) {
    const req = this._requested;
    const live = (r) => nowFrame - r.at < this.requestTtlFrames;
    for (const [id, rs] of req) req.set(id, rs.filter(live));
    const out = [];
    for (const { segmentId, lo, hi } of this.missing()) {
      const rs = req.get(segmentId) ?? [];
      for (const [a, b] of gaps(rs, lo, hi)) {
        out.push({ segmentId, lo: a, hi: b });
        rs.push({ start: a, end: b, at: nowFrame });
      }
      rs.sort((x, y) => x.start - y.start);
      req.set(segmentId, rs);
    }
    return out;
  }

  setGains(gains, master) {
    const n = sounding(this.state) ? this.glideFrames : 0;
    const at = (i) => (Number.isFinite(gains[i]) ? gains[i] : 0);
    this._tracks.forEach((t, i) => aim(t.gain, at(i), n));
    aim(this._master, Number.isFinite(master) ? master : 1, n);
  }

  setBounds(startFrame, endFrame) {
    if (!Number.isFinite(startFrame) || !(endFrame >= startFrame))
      throw new RangeError("invalid bounds");
    const prevPos = this.cur.pos;
    this._start = startFrame;
    this._end = endFrame;
    this.cur.pos = this._clamp(this.cur.pos);
    if (
      sounding(this.state) &&
      this.cur.pos !== prevPos &&
      this._clampedFrom === null
    ) {
      this._clampedFrom = {
        pos: prevPos,
        rate: this.cur.rate,
        k: this.cur.k,
        dir: this.cur.dir,
      };
    }
    if (this._pendingSeek !== null)
      this._pendingSeek = this._clamp(this._pendingSeek);
  }

  _clamp(frame) {
    return Math.min(this._end, Math.max(this._start, frame));
  }

  seek(frame) {
    if (!Number.isFinite(frame)) throw new RangeError("seek frame not finite");
    const f = this._clamp(frame);
    this._pendingEdge = null;
    this._clampedFrom = null;
    if (this.state === "parked") this.state = "stopped";
    if (!sounding(this.state)) this._setCursor(this.cur, f, this.cur.rate);
    else if (this._layoutFadeLeft > 0 && this._layoutFadePos === 0) {
      this._fadeLeft = 0;
      this._fadePos = 0;
      this._pendingSeek = f;
      this._applyPending(false);
    } else if (this._fadeLeft > 0) this._pendingSeek = f;
    else this._beginFade(f, this.cur.rate);
  }

  setRate(rate) {
    if (!Number.isFinite(rate)) throw new RangeError("rate not finite");
    const r = Math.min(MAX_ABS_RATE, Math.max(-MAX_ABS_RATE, rate));
    if (!sounding(this.state)) this._setCursor(this.cur, this.cur.pos, r);
    else if (this._fadeLeft > 0) this._pendingRate = r;
    else if (r !== this.cur.rate) this._beginFade(this.cur.pos, r);
  }

  play(opts) {
    const st = this.state;
    if (st === "playing" || st === "priming") return;
    const c = this.cur;
    if (st === "stopping") return this._startPlaying();
    if (c.rate > 0 && c.pos >= this._end) return this._repark("end");
    if (c.rate < 0 && c.pos <= this._start) return this._repark("start");
    this._amp.value = 0;
    if (opts?.prime === false || this._missingTracks(null) === 0)
      return this._startPlaying();
    this.state = "priming";
    this._primeWaited = 0;
  }

  pause() {
    if (this.state === "priming") {
      this.state = "stopped";
      this._clearLayoutFade();
      this._clampedFrom = null;
    }
    if (this.state !== "playing") return;
    this.state = "stopping";
    aim(this._amp, 0, this.xfadeFrames);
    if (this._amp.left === 0) this._settle("stopped");
  }

  _repark(side) {
    this.state = "parked";
    const frame = side === "end" ? this._end : this._start;
    this._pendingEdge = { side, frame };
  }

  _startPlaying() {
    this.state = "playing";
    aim(this._amp, 1, this.xfadeFrames);
  }

  _setCursor(c, pos, rate) {
    const a = Math.abs(rate);
    c.pos = pos;
    c.rate = rate;
    c.k = a >= 2 ? Math.floor(a) : 1;
    if (rate !== 0) this.dir = rate > 0 ? 1 : -1;
    c.dir = this.dir;
  }

  _beginFade(pos, rate) {
    if (this.xfadeFrames <= 0) return this._setCursor(this.cur, pos, rate);
    const old = this.cur;
    this.cur = this.prev;
    this.prev = old;
    this._setCursor(this.cur, pos, rate);
    this._fadeLeft = this.xfadeFrames;
    this._fadePos = 0;
  }

  _applyPending(fade) {
    const { _pendingSeek: s, _pendingRate: r } = this;
    this._pendingSeek = null;
    this._pendingRate = null;
    const c = this.cur;
    const pos = s ?? c.pos;
    const rate = r ?? c.rate;
    if (!fade) this._setCursor(c, pos, rate);
    else if (s !== null || rate !== c.rate) this._beginFade(pos, rate);
  }

  _settle(state) {
    this.state = state;
    this._fadeLeft = 0;
    this._fadePos = 0;
    this._clearLayoutFade();
    this._clampedFrom = null;
    for (const t of this._tracks) aim(t.gain, t.gain.target, 0);
    aim(this._master, this._master.target, 0);
    this._applyPending(false);
  }

  _missingTracks(report) {
    const p = this.cur.pos;
    const rev = this.dir < 0;
    const i = Math.floor(p);
    const gap = (s) =>
      gaps(s.windows, Math.max(s.start, i - 1), Math.min(s.end, i + 3));
    let count = 0;
    this._tracks.forEach((t, trackIndex) => {
      const reads = (s) => s.start <= p && (p < s.end || (rev && p <= s.end));
      if (!t.segs.some((s) => reads(s) && gap(s).length > 0)) return;
      count++;
      if (report === null || t.starved) return;
      t.starved = true;
      t.decayLeft = 0;
      report.starved.push({ trackIndex, trackId: t.id, frame: p });
    });
    return count;
  }

  _primeStep(report) {
    const ready = this._missingTracks(null) === 0;
    if (!ready && this._primeWaited++ < this.primeTimeoutFrames) return false;
    if (!ready) this._missingTracks(report);
    this._startPlaying();
    return true;
  }

  _tap(seg, idx, into, j) {
    const i = Math.min(seg.end - 1, Math.max(seg.start, idx));
    const w = findWindow(seg, i);
    if (w === null) this._miss = true;
    into[j] = w === null ? 0 : w.l[i - w.start];
    into[j + 4] = w === null ? 0 : w.r[i - w.start];
  }

  _readSeg(seg, p) {
    const i1 = Math.floor(p);
    const t = p - i1;
    const y = this._y;
    this._tap(seg, i1, y, 1);
    if (t === 0) {
      this._t[0] = y[1];
      this._t[1] = y[5];
      return;
    }
    this._tap(seg, i1 - 1, y, 0);
    this._tap(seg, i1 + 1, y, 2);
    this._tap(seg, i1 + 2, y, 3);
    this._t[0] = readCubic(y[0], y[1], y[2], y[3], t);
    this._t[1] = readCubic(y[4], y[5], y[6], y[7], t);
  }

  _trackAt(track, c, out) {
    out.fill(0);
    const p = c.pos;
    for (const seg of track.segs) {
      if (c.rate === 0 || p < seg.start || p >= seg.end) continue;
      let sl = 0;
      let sr = 0;
      for (let j = 0; j < c.k; j++) {
        this._readSeg(seg, p + c.dir * j);
        sl += this._t[0];
        sr += this._t[1];
      }
      const e = envAt(seg, p);
      out[0] += (c.k > 1 ? sl / c.k : sl) * e;
      out[1] += (c.k > 1 ? sr / c.k : sr) * e;
    }
  }

  _trackFrame(t, trackIndex, g, report, cur = this.cur, prev = this.prev) {
    const v = this._v;
    this._miss = false;
    this._trackAt(t, cur, v);
    const miss = this._miss;
    if (g < 1) {
      const pv = this._pv;
      this._trackAt(t, prev, pv);
      for (let c = 0; c < 2; c++) v[c] = pv[c] * (1 - g) + v[c] * g;
    }
    const { declickFrames: D, xfadeFrames: X } = this;
    if (miss && !t.starved) {
      t.starved = true;
      t.decay.set(t.last);
      t.decayLeft = D;
      if (report !== null)
        report.starved.push({ trackIndex, trackId: t.id, frame: cur.pos });
    } else if (!miss && t.starved) {
      t.starved = false;
      t.recoverLeft = Math.round(X - ((X - t.recoverLeft) * t.decayLeft) / D);
    }
    const h = t.decayLeft > 0 ? --t.decayLeft / D : 0;
    const f = t.recoverLeft > 0 && !miss ? 1 - t.recoverLeft-- / X : 1;
    const gain = stepGlide(t.gain);
    for (let c = 0; c < 2; c++) {
      const x = t.decay[c] * h + (miss ? 0 : v[c] * Math.max(0, f - h));
      if (!miss) t.last[c] = x;
      v[c] = x * gain;
    }
  }

  _frame(outL, outR, i, report) {
    this._clampedFrom = null;
    const fading = this._fadeLeft > 0;
    const amp = stepGlide(this._amp);
    const k = stepGlide(this._master) * amp;
    const g = fading ? 1 - this._fadeLeft / this.xfadeFrames : 1;
    const peaks = this.quantumPeaks;
    const n = this._tracks.length;
    let sumL = 0;
    let sumR = 0;
    for (let ti = 0; ti < n; ti++) {
      this._trackFrame(this._tracks[ti], ti, g, report);
      const v = this._v;
      peaks[2 * ti] = Math.max(peaks[2 * ti], Math.abs(v[0]));
      peaks[2 * ti + 1] = Math.max(peaks[2 * ti + 1], Math.abs(v[1]));
      sumL += v[0];
      sumR += v[1];
    }
    if (this._layoutFadeLeft > 0) {
      const p = this._layoutFadePos;
      const w = layoutFadeWeight(p, this._layoutFadeLen);
      sumL = this._layoutTailL[p] * (1 - w) + sumL * w;
      sumR = this._layoutTailR[p] * (1 - w) + sumR * w;
      this._layoutFadePos++;
      this._layoutFadeLeft--;
    }
    outL[i] = sumL * k;
    outR[i] = sumR * k;
    peaks[2 * n] = Math.max(peaks[2 * n], Math.abs(outL[i]));
    peaks[2 * n + 1] = Math.max(peaks[2 * n + 1], Math.abs(outR[i]));
    this._advance(report, fading);
    if (this.state === "stopping" && this._amp.left === 0)
      this._settle("stopped");
  }

  _advance(report, fading) {
    const c = this.cur;
    const np = c.pos + c.rate;
    const end = c.rate > 0 && np >= this._end;
    const hold = fading && this._pendingSeek !== null;
    if (!hold && (end || (c.rate < 0 && np <= this._start)))
      return this._park(report, end ? "end" : "start");
    c.pos = this._clamp(np);
    if (!fading) return;
    this.prev.pos = this._clamp(this.prev.pos + this.prev.rate);
    this._fadePos++;
    if (--this._fadeLeft === 0) {
      this._fadePos = 0;
      this._applyPending(true);
    }
  }

  _park(report, side) {
    const frame = side === "end" ? this._end : this._start;
    this.cur.pos = frame;
    this._edgeHit = true;
    report.edge = { side, frame };
    this._settle("parked");
  }

  render(outL, outR) {
    const rep = this._report;
    rep.starved.length = 0;
    rep.evicted.length = 0;
    rep.edge = this.state === "parked" ? this._pendingEdge : null;
    this._pendingEdge = null;
    for (const k of this._dropped) rep.evicted.push(k);
    this._dropped.length = 0;
    this.quantumPeaks.fill(0);
    outL.fill(0);
    outR.fill(0);
    this._edgeHit = false;
    const n = outL.length;
    let i = 0;
    for (; i < n && !this._edgeHit; i++) {
      if (this.state === "priming" && !this._primeStep(rep)) continue;
      if (!sounding(this.state)) break;
      this._frame(outL, outR, i, rep);
    }
    const m = this._edgeHit ? Math.min(this.declickFrames, n - i) : 0;
    const l0 = outL[i - 1];
    const r0 = outR[i - 1];
    for (let j = 0; j < m; j++, i++) {
      outL[i] = (l0 * (m - 1 - j)) / m;
      outR[i] = (r0 * (m - 1 - j)) / m;
    }
    return rep;
  }
}

if (
  typeof AudioWorkletProcessor !== "undefined" &&
  typeof registerProcessor === "function"
) {
  const tag = (x) => Object.prototype.toString.call(x);
  const fin = Number.isFinite;
  const posInt = (x) => Number.isInteger(x) && x > 0;
  const posNum = (x) => fin(x) && x > 0;
  const obj = (x) => x !== null && typeof x === "object";
  const maybe = (x, ok) => x === undefined || ok(x);
  const every = (a, ok) => Array.isArray(a) && a.every(ok);
  const validEnv = (e) =>
    tag(e) === "[object Float64Array]" &&
    e.length % 2 === 0 &&
    e.every((v, i) => fin(v) && (i % 2 === 1 || i < 2 || v >= e[i - 2]));
  const validSegment = (s) =>
    obj(s) &&
    [s.id, s.startFrame, s.endFrame].every(fin) &&
    s.endFrame > s.startFrame &&
    (s.channels === 1 || s.channels === 2) &&
    validEnv(s.env);
  const validTrack = (t) =>
    obj(t) && typeof t.id === "string" && every(t.segments, validSegment);
  const validPcm = (c, len) =>
    tag(c) === "[object Float32Array]" && c.length > 0 && c.length === len;
  const validWindow = (w) =>
    obj(w) &&
    fin(w.segmentId) &&
    Number.isInteger(w.startFrame) &&
    every(w.channels, (c) => validPcm(c, w.channels[0].length)) &&
    w.channels.length > 0;
  const VALID = {
    layout: (m) =>
      obj(m.layout) &&
      every(m.layout.tracks, validTrack) &&
      maybe(m.seekFrame, fin),
    load: (m) => validWindow(m.window),
    gains: (m) => every(m.gains, fin) && fin(m.master),
    bounds: (m) =>
      fin(m.startFrame) && fin(m.endFrame) && m.endFrame >= m.startFrame,
    seek: (m) => fin(m.frame),
    rate: (m) => fin(m.rate),
    play: (m) => maybe(m.prime, (x) => typeof x === "boolean"),
    pause: () => true,
    config: (m) => maybe(m.tickQuanta, posInt) && maybe(m.budgetBytes, posNum),
  };
  const APPLY = {
    layout: (p, m) => p.layout(m.layout, m.seq, m.seekFrame),
    load: (p, m) => p.evicted(p.core.load(m.window)),
    gains: (p, m) => p.core.setGains(m.gains, m.master),
    bounds: (p, m) => {
      const b = p.core.position;
      p.core.setBounds(m.startFrame, m.endFrame);
      if (p.core.position !== b) p.tickDue = true;
    },
    seek: (p, m) => p.core.seek(m.frame),
    rate: (p, m) => p.core.setRate(m.rate),
    play: (p, m) => p.core.play({ prime: m.prime !== false }),
    pause: (p) => p.core.pause(),
    config: (p, m) => p.configure(m),
  };
  const NEEDS_AFTER = new Set(["layout", "seek", "rate", "load"]);
  const TICK_AFTER = new Set(["seek", "rate", "play", "pause"]);

  class SharecutTransportProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      const o = options?.processorOptions ?? {};
      const budgetBytes = posNum(o.budgetBytes) ? o.budgetBytes : undefined;
      this.core = new SignedRateCore({ sampleRate, budgetBytes });
      const tq = o.tickQuanta;
      this.tickQuanta = posInt(tq) ? tq : CORE_DEFAULTS.tickQuanta;
      this.ackSeq = 0;
      this.layoutSeq = 0;
      this.heldFrom = null;
      this.stopped = false;
      this.faulted = false;
      this.quanta = 0;
      this.tickDue = false;
      this.acc = new Float32Array(this.core.quantumPeaks.length);
      this.scratch = new Float32Array(128);
      this.port.onmessage = (e) => this.onMessage(e?.data);
    }

    onMessage(m) {
      if (!obj(m)) return;
      if (m.type === "stop") {
        this.stopped = true;
        this.port.close();
        return;
      }
      const type = typeof m.type === "string" ? m.type : "";
      if (!fin(m.seq) || !Object.hasOwn(VALID, type)) return;
      try {
        if (!VALID[type](m)) return;
        APPLY[type](this, m);
      } catch {
        return;
      }
      this.ackSeq = m.seq;
      if (this.heldFrom === null && this.core.pending) this.heldFrom = m.seq;
      this.release();
      if (TICK_AFTER.has(type)) this.tickDue = true;
      if (NEEDS_AFTER.has(type)) this.postNeeds();
    }

    get acked() {
      return this.heldFrom === null ? this.ackSeq : this.heldFrom - 1;
    }

    release() {
      if (this.heldFrom === null || this.core.pending) return;
      this.heldFrom = null;
      this.tickDue = true;
    }

    layout(layout, seq, seekFrame) {
      this.core.setLayout(
        layout,
        seekFrame !== undefined ? { seekFrame } : undefined,
      );
      this.layoutSeq = seq;
      this.acc = new Float32Array(this.core.quantumPeaks.length);
      if (seekFrame !== undefined) this.tickDue = true;
    }

    evicted({ evicted: keys, overBudget }) {
      if (keys.length === 0 && !overBudget) return;
      const { bytes } = this.core;
      this.port.postMessage({ type: "evicted", keys, bytes, overBudget });
    }

    configure(m) {
      if (m.tickQuanta !== undefined) this.tickQuanta = m.tickQuanta;
      if (m.budgetBytes !== undefined) this.core.budgetBytes = m.budgetBytes;
    }

    postNeeds() {
      const ranges = this.core.pendingNeeds(currentFrame);
      if (ranges.length === 0) return;
      const { acked: ackSeq, core } = this;
      this.port.postMessage({ type: "need", ackSeq, dir: core.dir, ranges });
    }

    postTick(n) {
      const { acked: ackSeq, core, layoutSeq } = this;
      const peaks = this.acc.slice();
      const { state, position: frame, rate } = core;
      const ctxFrame = currentFrame + n;
      const msg = { ackSeq, layoutSeq, state, frame, rate, ctxFrame, peaks };
      this.port.postMessage({ type: "tick", ...msg }, [peaks.buffer]);
      this.acc.fill(0);
      this.quanta = 0;
      this.tickDue = false;
    }

    process(_inputs, outputs) {
      if (this.stopped) return false;
      const out = outputs[0];
      if (!out || out.length === 0) return true;
      const L = out[0];
      if (out.length < 2 && this.scratch.length !== L.length)
        this.scratch = new Float32Array(L.length);
      const R = out.length > 1 ? out[1] : this.scratch;
      const c = this.core;
      const before = c.state;
      let rep = null;
      try {
        if (!this.faulted) rep = c.render(L, R);
      } catch (e) {
        this.faulted = true;
        const message = String(e?.message ?? e);
        this.port.postMessage({ type: "fault", message });
      }
      if (rep === null) {
        L.fill(0);
        R.fill(0);
        return true;
      }
      this.release();
      this.report(rep);
      this.collect(c.quantumPeaks);
      if (c.state !== before || rep.edge) this.tickDue = true;
      const live = c.state !== "stopped" && c.state !== "parked";
      if (this.tickDue || (live && this.quanta >= this.tickQuanta)) {
        this.postTick(L.length);
        this.postNeeds();
      }
      return true;
    }

    collect(p) {
      if (this.acc.length !== p.length) this.acc = new Float32Array(p.length);
      for (let i = 0; i < p.length; i++)
        if (p[i] > this.acc[i]) this.acc[i] = p[i];
      this.quanta++;
    }

    report(rep) {
      const { acked: ackSeq, core, port } = this;
      for (const s of rep.starved)
        port.postMessage({ type: "starved", ackSeq, ...s });
      if (rep.edge) port.postMessage({ type: "edge", ackSeq, ...rep.edge });
      const overBudget = core.bytes > core.budgetBytes;
      if (rep.evicted.length > 0)
        this.evicted({ evicted: rep.evicted.slice(), overBudget });
    }
  }

  registerProcessor("sharecut-transport", SharecutTransportProcessor);
}

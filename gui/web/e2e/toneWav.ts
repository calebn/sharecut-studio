export const TONE_STEP_SEC = 1;
export const TONE_BASE_HZ = 500;
export const TONE_SPACING_HZ = 250;
export const TONE_SAMPLE_RATE = 24000;

export function toneStepHz(step: number): number {
  return TONE_BASE_HZ + TONE_SPACING_HZ * step;
}

export function toneStepAt(sec: number): number {
  return Math.max(0, Math.floor(sec / TONE_STEP_SEC));
}

export function toneStepCount(seconds: number): number {
  return Math.ceil(seconds / TONE_STEP_SEC);
}

export function toneStepForHz(hz: number, steps: number): number | null {
  const step = Math.round((hz - TONE_BASE_HZ) / TONE_SPACING_HZ);
  if (step < 0 || step >= steps) return null;
  return Math.abs(toneStepHz(step) - hz) <= TONE_SPACING_HZ / 4 ? step : null;
}

export function toneWav(
  seconds: number,
  sampleRate = TONE_SAMPLE_RATE,
  amplitude = 0.5,
): Buffer {
  const n = Math.floor(seconds * sampleRate);
  const dataSize = n * 2;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + dataSize, 4);
  buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(dataSize, 40);
  let phase = 0;
  for (let i = 0; i < n; i += 1) {
    const hz = toneStepHz(toneStepAt(i / sampleRate));
    phase += (2 * Math.PI * hz) / sampleRate;
    buf.writeInt16LE(
      Math.round(Math.sin(phase) * amplitude * 32767),
      44 + i * 2,
    );
  }
  return buf;
}

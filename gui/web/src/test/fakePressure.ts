import type { PressureParts } from "../record/keeper/pressureFeed";
import type { ComputePressureLevel } from "../record/keeper/pressureLadder";

/** Until a step that the last look made is over. */
async function settled(): Promise<void> {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

/** A computer whose load a test sets, looked at once for each second of `pass`. */
export function fakePressure() {
  const looks = new Set<() => void>();
  const cpu = new Set<(level: ComputePressureLevel) => void>();
  const battery = { level: 1, charging: false };
  const frames = { total: 0, lost: 0 };
  let lostEach = 0;
  const parts: PressureParts = {
    watchCpu: (tell) => {
      cpu.add(tell);
      return () => cpu.delete(tell);
    },
    frames: () => ({ ...frames }),
    battery: async () => battery,
    every: (_ms, look) => {
      looks.add(look);
      return () => looks.delete(look);
    },
  };
  return {
    parts,
    battery,
    cpu: (level: ComputePressureLevel) => {
      for (const tell of cpu) tell(level);
    },
    /** Of the 30 pictures of a second. */
    loseFrames: (each: number) => {
      lostEach = each;
    },
    watchers: () => looks.size + cpu.size,
    pass: async (seconds: number) => {
      for (let i = 0; i < seconds; i += 1) {
        frames.total += 30;
        frames.lost += lostEach;
        await settled();
        for (const look of [...looks]) look();
        await settled();
      }
    },
  };
}

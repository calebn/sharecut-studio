import { readVideoSegmentRecord } from "./videoSegmentRecord";

export type SegmentClaims = {
  claim(index: number): Promise<boolean>;
  release(index: number): void;
  take(index: number): (() => void) | null;
  releaseAll(): void;
};

function lockIfFree(name: string): Promise<(() => void) | "busy" | null> {
  const locks = typeof navigator === "undefined" ? null : navigator.locks;
  if (!locks) return Promise.resolve(null);
  return new Promise((resolve) => {
    void locks
      .request(name, { ifAvailable: true }, (lock) => {
        if (!lock) {
          resolve("busy");
          return;
        }
        return new Promise<void>((release) => resolve(() => release()));
      })
      .catch(() => resolve(null));
  });
}

export function createSegmentClaims(store: {
  readonly openDir: () => Promise<FileSystemDirectoryHandle>;
  readonly lockName: (index: number) => string;
}): SegmentClaims {
  const held = new Map<number, () => void>();

  const reserved = async (index: number): Promise<boolean> => {
    const stored = await readVideoSegmentRecord(await store.openDir(), index);
    if (stored.kind === "missing") return false;
    return stored.kind === "unreadable" || stored.record.state !== "open";
  };

  return {
    claim: async (index) => {
      if (held.has(index)) return true;
      const release = await lockIfFree(store.lockName(index));
      if (release === "busy") return false;
      let free = false;
      try {
        free = !(await reserved(index));
      } finally {
        if (!free) release?.();
      }
      if (free && release) held.set(index, release);
      return free;
    },
    release: (index) => {
      held.get(index)?.();
      held.delete(index);
    },
    take: (index) => {
      const release = held.get(index) ?? null;
      held.delete(index);
      return release;
    },
    releaseAll: () => {
      for (const release of held.values()) release();
      held.clear();
    },
  };
}

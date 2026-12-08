let previewing = false;
let lifted = 0;

export function setHistoryPreviewGate(on: boolean): void {
  previewing = on;
}

export function historyPreviewGateHolds(): boolean {
  return previewing && lifted === 0;
}

export function withoutHistoryPreviewGate<T>(read: () => T): T {
  lifted += 1;
  try {
    return read();
  } finally {
    lifted -= 1;
  }
}

let adder: (() => void) | null = null;

export function mountDeliverChapterAdd(fn: () => void): () => void {
  adder = fn;
  return () => {
    if (adder === fn) adder = null;
  };
}

export function deliverChapterAdd(): (() => void) | null {
  return adder;
}

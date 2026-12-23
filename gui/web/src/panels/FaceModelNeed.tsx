import { useEffect, useRef } from "react";
import type { FaceModelAsk } from "../hooks/useFaceModelAsk";
import { ModelNeedRow, useModelResume } from "../models";

/** Offers the face model that an auto-frame stopped for, and runs it again once it is here. */
export function FaceModelNeed({ ask }: { readonly ask: FaceModelAsk | null }) {
  const { stopFor, clear } = useModelResume(() => ask?.again());
  const model = ask?.model ?? null;
  const waiting = useRef<typeof model>(null);
  useEffect(() => {
    if (waiting.current === model) return;
    waiting.current = model;
    if (model) stopFor(model);
    else clear();
  }, [model, stopFor, clear]);
  return model ? <ModelNeedRow model={model} /> : null;
}

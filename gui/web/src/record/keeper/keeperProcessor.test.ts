import { runInNewContext } from "node:vm";
import { expect, it, vi } from "vitest";
import source from "./keeperProcessor.js?raw";

it("stamps each chunk with the clock of the audio thread, and skips a missing input", () => {
  const post = vi.fn();
  let make!: new () => { process: (inputs: Float32Array[][]) => boolean };
  runInNewContext(source, {
    AudioWorkletProcessor: class {
      port = { postMessage: post };
    },
    Date: { now: () => 77 },
    registerProcessor: (_name: string, ctor: typeof make) => {
      make = ctor;
    },
  });
  const processor = new make();
  expect(processor.process([[]])).toBe(true);
  expect(post).not.toHaveBeenCalled();
  const pcm = new Float32Array([0.5, -0.5]);
  expect(processor.process([[pcm]])).toBe(true);
  expect(post).toHaveBeenCalledExactlyOnceWith({ pcm, capturedAt: 77 });
});

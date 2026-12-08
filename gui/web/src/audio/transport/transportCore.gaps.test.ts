import { describe, expect, it } from "vitest";
import { SignedRateCore } from "./transportProcessor.js";

const Q = 128;

function parkedAtStart(): SignedRateCore {
  const c = new SignedRateCore({
    sampleRate: 1000,
    xfadeFrames: 0,
    glideFrames: 0,
  });
  c.setLayout({ tracks: [] });
  c.setBounds(0, 1000);
  c.setRate(-1);
  c.seek(0);
  c.play({ prime: false });
  return c;
}

function quantum(c: SignedRateCore) {
  return c.render(new Float32Array(Q), new Float32Array(Q));
}

describe("SignedRateCore reparked edge", () => {
  it("reports the edge of a play that reparks on the next quantum", () => {
    const c = parkedAtStart();
    expect(c.state).toBe("parked");
    expect(quantum(c).edge).toEqual({ side: "start", frame: 0 });
    expect(quantum(c).edge).toBeNull();
  });

  it("drops the pending edge when a seek follows before a quantum renders", () => {
    const c = parkedAtStart();
    c.seek(500);
    expect(c.state).toBe("stopped");
    expect(quantum(c).edge).toBeNull();
  });

  it("keeps the pending edge when the rate changes before a quantum renders", () => {
    const c = parkedAtStart();
    c.setRate(1);
    expect(c.state).toBe("parked");
    expect(quantum(c).edge).toEqual({ side: "start", frame: 0 });
  });

  it("drops the pending edge when the next play does not park", () => {
    const c = parkedAtStart();
    c.setBounds(-1000, 1000);
    c.play({ prime: false });
    expect(c.state).toBe("playing");
    expect(quantum(c).edge).toBeNull();
  });

  it("drops the pending edge on a seek, a rate flip and a play with no render between", () => {
    const c = parkedAtStart();
    c.setRate(1);
    c.seek(500);
    c.play({ prime: false });
    expect(c.state).toBe("playing");
    expect(quantum(c).edge).toBeNull();
    expect(c.state).toBe("playing");
    expect(c.position).toBe(500 + Q);
  });

  it("drops a pending end edge when a seek and a play follow", () => {
    const c = parkedAtStart();
    c.setRate(1);
    c.seek(1000);
    c.play({ prime: false });
    expect(c.state).toBe("parked");
    c.seek(10);
    expect(quantum(c).edge).toBeNull();
  });

  it("still reports an edge that was reparked after the earlier one was dropped", () => {
    const c = parkedAtStart();
    c.seek(500);
    c.setRate(-1);
    c.seek(0);
    c.play({ prime: false });
    expect(quantum(c).edge).toEqual({ side: "start", frame: 0 });
  });
});

describe("SignedRateCore seek after an end edge", () => {
  it("stops a parked core on seek and resumes it on the play that follows", () => {
    const c = new SignedRateCore({
      sampleRate: 1000,
      xfadeFrames: 0,
      glideFrames: 0,
    });
    c.setLayout({ tracks: [] });
    c.setBounds(0, 1000);
    c.seek(900);
    c.play({ prime: false });
    for (let i = 0; i < 2; i++) quantum(c);
    expect(c.state).toBe("parked");
    c.seek(1);
    expect(c.state).toBe("stopped");
    c.play({ prime: false });
    expect(c.state).toBe("playing");
    quantum(c);
    expect(c.position).toBe(1 + Q);
  });
});

describe("SignedRateCore transitions", () => {
  function core(xfadeFrames: number, end = 1000): SignedRateCore {
    const c = new SignedRateCore({
      sampleRate: 1000,
      xfadeFrames,
      glideFrames: 0,
    });
    c.setLayout({
      tracks: [
        {
          id: "t",
          segments: [
            {
              id: 1,
              startFrame: 0,
              endFrame: end,
              channels: 1,
              env: new Float64Array(0),
            },
          ],
        },
      ],
    });
    c.setBounds(0, end);
    return c;
  }

  it("pause while priming returns to stopped and holds the cursor", () => {
    const c = core(0);
    c.seek(100);
    c.play();
    expect(c.state).toBe("priming");
    c.pause();
    expect(c.state).toBe("stopped");
    quantum(c);
    expect(c.position).toBe(100);
  });

  it("play while stopping resumes playing without priming", () => {
    const c = core(100);
    c.seek(100);
    c.play({ prime: false });
    quantum(c);
    c.pause();
    expect(c.state).toBe("stopping");
    c.play();
    expect(c.state).toBe("playing");
  });

  it("parks with an end edge when the next frame lands exactly on the end", () => {
    const c = core(0, 256);
    c.seek(128);
    c.play({ prime: false });
    const r = quantum(c);
    expect(r.edge).toEqual({ side: "end", frame: 256 });
    expect(c.state).toBe("parked");
  });

  it("a primed replay from a reparked core does not report the old edge", () => {
    const c = new SignedRateCore({
      sampleRate: 1000,
      xfadeFrames: 0,
      glideFrames: 0,
    });
    c.setLayout({
      tracks: [
        {
          id: "a",
          segments: [
            {
              id: 1,
              startFrame: 0,
              endFrame: 1000,
              channels: 1,
              env: new Float64Array(0),
            },
          ],
        },
      ],
    });
    c.setBounds(0, 1000);
    c.setRate(-1);
    c.seek(0);
    c.play();
    expect(c.state).toBe("parked");
    c.setRate(1);
    c.play();
    expect(c.state).toBe("priming");
    expect(quantum(c).edge).toBeNull();
    expect(c.state).toBe("priming");
  });
});

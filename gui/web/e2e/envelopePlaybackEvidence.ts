import { createHash } from "node:crypto";
import fs from "node:fs";
import { expect, type Page } from "@playwright/test";
import { drainAudioTap } from "./audioTap";
import type { InteractionReceipt } from "./interactionEvidence";
import { setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";
import { trackHeaderButton, trackHeaderOf } from "./trackHeader";

function loudestRms(frames: readonly number[][]): number {
  let loudest = 0;
  for (const frame of frames) {
    if (frame.length === 0) continue;
    let sumSq = 0;
    for (const sample of frame) sumSq += sample * sample;
    loudest = Math.max(loudest, Math.sqrt(sumSq / frame.length));
  }
  return loudest;
}

function trackLabelForId(projectPath: string, trackId: string): string {
  const data = JSON.parse(fs.readFileSync(projectPath, "utf8")) as {
    timeline?: { tracks?: Array<{ id?: string; label?: string }> };
  };
  const track = data.timeline?.tracks?.find((t) => t.id === trackId);
  return track?.label ?? trackId;
}

export async function proveHostEnvelopePlayback(
  page: Page,
  projectPath: string,
  trackId: string,
  receipts: InteractionReceipt[],
) {
  let primary: unknown;
  let phase = "arm-proxy-observer";
  const clock = page.locator(".sys-player-now").first();
  const label = trackLabelForId(projectPath, trackId);
  const header = trackHeaderOf(trackHeaderButton(page, label));
  const solo = header.locator('button[data-kind="solo"]');
  let soloedByUs = false;
  let startSec = 0;
  let endSec = 0;
  let heardRms = 0;
  let stemUrl = "";
  try {
    await setAudition(page, "fx");
    await header.hover();
    if ((await solo.getAttribute("aria-pressed")) !== "true") {
      await solo.click();
      soloedByUs = true;
      await expect(solo).toHaveAttribute("aria-pressed", "true");
    }
    await page.locator(".sys-player-time").first().click();
    const goToTime = page.getByRole("textbox", { name: "Go to time" });
    await goToTime.fill("2s");
    await goToTime.press("Enter");
    await expect(goToTime).toHaveCount(0);
    await drainAudioTap(page);
    phase = "proxy-playback";
    startSec = parseTimecodeSec(await clock.innerText());
    await page.getByRole("button", { name: "Play", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Pause", exact: true }),
    ).toBeVisible();
    await expect
      .poll(
        async () => {
          endSec = parseTimecodeSec(await clock.innerText());
          const drained = await drainAudioTap(page);
          heardRms = Math.max(heardRms, loudestRms(drained.frames));
          return endSec - startSec > 0.7 && heardRms > 0.005;
        },
        { message: "host proxy playback advances with audible audio" },
      )
      .toBe(true);
    await page.getByRole("button", { name: "Pause", exact: true }).click();
    phase = "fetch-rendered-stem";
    stemUrl = `/api/audio?path=${encodeURIComponent(projectPath)}&kind=stem&track_id=${encodeURIComponent(trackId)}&rerender=true`;
    const fullResponse = await page.request.get(stemUrl);
    expect(
      fullResponse.ok(),
      `stem fetch ${fullResponse.status()}: ${await fullResponse.text()}`,
    ).toBe(true);
    expect(fullResponse.headers()["content-type"]).toMatch(/audio\//);
    const full = await fullResponse.body();
    decodePcm(full);
    return {
      pcm: full,
      heardRms,
      receipt: {
        route: {
          path: "/api/audio",
          kind: "stem",
          trackId,
        },
        response: {
          status: fullResponse.status(),
          contentType: fullResponse.headers()["content-type"],
          fullBytes: full.length,
          fullSha256: createHash("sha256").update(full).digest("hex"),
        },
        proxyPlayback: {
          startSec,
          endSec,
          heardRms,
        },
        scope:
          "Real host ProxyEngine playback advancing with audible Web Audio tap output, paired with the rendered stem PCM resource for sample-exact gain verification",
      },
    };
  } catch (error) {
    primary = error;
    throw error;
  } finally {
    if (soloedByUs) {
      await header.hover().catch(() => undefined);
      await solo.click().catch(() => undefined);
    }
    receipts.push({
      checkpoint: "host-proxy-stem-observer-terminal",
      observation: {
        phase,
        failed: primary !== undefined,
        stemUrl,
        startSec,
        endSec,
        heardRms,
      },
    });
  }
}
function decodePcm(bytes: Buffer) {
  expect(bytes.toString("ascii", 0, 4)).toBe("RIFF");
  expect(bytes.toString("ascii", 8, 12)).toBe("WAVE");
  let format:
    | {
        tag: number;
        channels: number;
        sampleRate: number;
        bits: number;
        block: number;
      }
    | undefined;
  let data: Buffer | undefined;
  let dataOffset = 0;
  for (let offset = 12; offset + 8 <= bytes.length; ) {
    const kind = bytes.toString("ascii", offset, offset + 4);
    const size = bytes.readUInt32LE(offset + 4);
    const body = bytes.subarray(offset + 8, offset + 8 + size);
    if (kind === "fmt ")
      format = {
        tag:
          body.readUInt16LE(0) === 65534
            ? body.readUInt16LE(24)
            : body.readUInt16LE(0),
        channels: body.readUInt16LE(2),
        sampleRate: body.readUInt32LE(4),
        block: body.readUInt16LE(12),
        bits: body.readUInt16LE(14),
      };
    if (kind === "data") {
      data = body;
      dataOffset = offset + 8;
    }
    offset += 8 + size + (size % 2);
  }
  if (!format || !data)
    throw new Error("Actual stem WAV lacks fmt/data chunks");
  if (!(format.tag === 1 && format.bits === 16))
    throw new Error(
      `PCM comparison requires observed signed16 WAV; got format ${format.tag}/${format.bits}`,
    );
  expect(data.length % format.block).toBe(0);
  return {
    format,
    data,
    dataOffset,
    frames: data.length / format.block,
    quantum: 1 / 32768,
  };
}
export function compareConstantEnvelopePcm(
  unity: Buffer,
  changed: Buffer,
  gain: number,
) {
  const before = decodePcm(unity),
    after = decodePcm(changed);
  expect(after.format).toEqual(before.format);
  expect(after.frames).toBe(before.frames);
  let baselineEnergy = 0,
    candidateEnergy = 0,
    errorEnergy = 0,
    maxError = 0;
  const samples = before.data.length / 2;
  for (let i = 0; i < samples; i++) {
    const a = before.data.readInt16LE(i * 2) / 32768;
    const b = after.data.readInt16LE(i * 2) / 32768;
    const error = b - gain * a;
    baselineEnergy += a * a;
    candidateEnergy += b * b;
    errorEnergy += error * error;
    maxError = Math.max(maxError, Math.abs(error));
  }
  const baselineRms = Math.sqrt(baselineEnergy / samples);
  const candidateRms = Math.sqrt(candidateEnergy / samples);
  const errorRms = Math.sqrt(errorEnergy / samples);
  const quantizationBound = before.quantum * Math.abs(gain) + after.quantum;
  expect(baselineRms).toBeGreaterThan(before.quantum * 100);
  expect(errorRms).toBeLessThanOrEqual(quantizationBound);
  return {
    format: before.format,
    frames: before.frames,
    samples,
    expectedGain: gain,
    baselineRms,
    candidateRms,
    ratio: candidateRms / baselineRms,
    errorRms,
    maxError,
    quantizationBound,
    boundReason:
      "One signed16 quantization step from each observed output, propagated through the known constant multiplier; fixed before runtime, not tuned to result",
  };
}

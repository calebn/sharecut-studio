import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type {
  GuestVideoPreflightInput,
  LiveVideoParticipantInput,
} from "../record/keeper/liveVideoPolicy";
import { AUDIO_STORAGE_RESERVE_BYTES } from "../record/keeper/videoCapabilities";
import type { VideoSegmentReclaimInput } from "../record/keeper/videoReclaim";
import { expectNoA11yViolations } from "../test/a11y";
import { RecordLiveVideoPanel } from "./RecordLiveVideoPanel";

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

function makeParticipants(count: number): LiveVideoParticipantInput[] {
  const list: LiveVideoParticipantInput[] = [];
  for (let i = 0; i < count; i += 1) {
    list.push({
      id: `peer-${String(i + 1)}`,
      displayName: i === 2 ? "  " : `Participant ${String(i + 1)}`,
      cameraEnabled: true,
      videoConsentGranted: true,
      speaking: i === 0,
      isLocal: i === 0,
    });
  }
  return list;
}

const PREFLIGHT_LOW_STORAGE: GuestVideoPreflightInput = {
  tier: "K2",
  camera: { width: 1280, height: 720, fps: 30 },
  durationMinutes: 20,
  availableStorageBytes: AUDIO_STORAGE_RESERVE_BYTES + 10 * 1024 * 1024,
  storagePersisted: false,
};

const KEEPER_SEGMENTS: readonly VideoSegmentReclaimInput[] = [
  {
    segmentIndex: 0,
    byteLength: 1_048_576,
    localSha256: SHA_A,
    landedSha256: SHA_A,
    fileAckReceived: true,
    landed: true,
    held: false,
    reclaimed: false,
  },
  {
    segmentIndex: 1,
    byteLength: 2_097_152,
    localSha256: SHA_B,
    landedSha256: null,
    fileAckReceived: false,
    landed: false,
    held: false,
    reclaimed: false,
  },
];

describe("RecordLiveVideoPanel", () => {
  afterEach(() => {
    window.localStorage.clear();
  });

  it("renders null when PODCAST_VIDEO or room video capability is off", () => {
    const { container: flagOff } = render(
      <RecordLiveVideoPanel
        videoEnabled={false}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
      />,
    );
    expect(flagOff.firstChild).toBeNull();

    const { container: capOff } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={false}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
      />,
    );
    expect(capOff.firstChild).toBeNull();
  });

  it("renders 4:3 tiles up to cap, preflight notices, keeper backlog, and passes axe", async () => {
    const { container } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(6)}
        prefersReducedMotion={true}
        preflightInput={PREFLIGHT_LOW_STORAGE}
        keeperSegments={KEEPER_SEGMENTS}
        cameraPermissionState="denied"
        unsupportedCodec={true}
        storageKeyScope="room-panel-1"
      />,
    );

    expect(screen.getByText("Live room video")).toBeTruthy();
    expect(screen.getByText("360p15")).toBeTruthy();
    expect(screen.getByText("192 kbps audio reserved")).toBeTruthy();
    expect(screen.getByText("Guest")).toBeTruthy();
    expect(screen.getAllByText("4-person video limit")).toHaveLength(2);
    expect(
      screen.getByText(
        "Camera permission is blocked; audio recording continues unaffected.",
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "Device video codec is unsupported; audio recording continues unaffected.",
      ),
    ).toBeTruthy();
    expect(screen.getByText("Saved on this device")).toBeTruthy();
    expect(
      screen.getByText(
        /3\.0 MiB on device · 2\.0 MiB pending upload · 1 landed · 1 reclaimable/,
      ),
    ).toBeTruthy();
    expect(container.querySelector(".record-live-tile--pulse")).toBeNull();

    await expectNoA11yViolations(container);
  });

  it("toggles local Audio only mode and persists per scope without blocking fallback", async () => {
    const user = userEvent.setup();
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
        cameraPermissionState="denied"
        storageKeyScope="room-panel-toggle"
      />,
    );

    const audioOnlyRadio = screen.getByRole("radio", { name: "Audio only" });
    expect(audioOnlyRadio.getAttribute("aria-checked")).toBe("false");

    await user.click(audioOnlyRadio);

    expect(audioOnlyRadio.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText("Camera off")).toBeTruthy();
    expect(
      window.localStorage.getItem(
        "sharecut:record-live-video-mode:room-panel-toggle",
      ),
    ).toBe("audio_only");
  });
});

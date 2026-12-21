import { useModels } from "../models";
import {
  type LiveVideoRoomGateInput,
  resolveLiveVideoRoomGate,
} from "./mapRoomToLiveVideo";

/**
 * Shared `PODCAST_VIDEO` + room `video` capability gate (`VID-16` Slices 2 & 4)
 * for Guest JoinSheet consent copy and RecordRoomLiveVideo panels.
 */
export function useRoomLiveVideoCapable(
  input: Omit<LiveVideoRoomGateInput, "modelsVideo">,
): boolean {
  const modelsVideo = useModels().video;
  return resolveLiveVideoRoomGate({ ...input, modelsVideo }).videoCapable;
}

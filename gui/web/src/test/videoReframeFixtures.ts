import { useDawStore } from "../state/dawStore";
import type {
  AutoReframeResponse,
  RenderedCaptionsResponse,
} from "../types/api.generated";
import type {
  SetCameraFramingPayload,
  SetCaptionsPayload,
  SetShotFramingPayload,
  SetVideoColorsPayload,
} from "../types/documentCommands.generated";
import { parseHistoryEntryId } from "../types/project";
import type {
  ProgramFramingView,
  ProgramView,
} from "../types/project.generated";
import { ApiError, type ModelNeeded } from "../utils/apiError";
import { USUAL_VIDEO_COLORS } from "../video/videoColors";
import { minimalProject } from "./fixtures";
import { programCamera, programShot, programView } from "./programFixtures";

export const FACE_MODEL: ModelNeeded = {
  id: "video-faces",
  variant: null,
  label: "Face finder",
  purpose: "framing faces in video",
  size: "~0.2 MB",
  sizeBytes: 232_589,
  state: "missing",
};

export const faceModelMissing = () =>
  new ApiError("model needed", "model_needed", 409, FACE_MODEL);

export function autoReframeResult(
  overrides: Partial<AutoReframeResponse> = {},
): AutoReframeResponse {
  return {
    camera_id: "cam-a",
    aspect: "9:16",
    cx: 0.48,
    cy: 0.36,
    zoom: 1.2,
    source: "face_pass",
    pixel_crop: { x: 420, y: 0, width: 608, height: 1080 },
    sampled_frames: 24,
    face_frames: 22,
    face_count_median: 1,
    split_recommended: false,
    outlier_count: 1,
    confidence: 0.94,
    ...overrides,
  };
}

export function renderedCaptions(
  overrides: Partial<RenderedCaptionsResponse> = {},
): RenderedCaptionsResponse {
  return {
    fmt: "ass",
    aspect: "9:16",
    width: 1080,
    height: 1920,
    highlight_active_word: false,
    cue_count: 14,
    word_count: 68,
    captions_digest: "deadbeef1234",
    text: "[Script Info]\nTitle: ShareCut Captions\n",
    ...overrides,
  };
}

/** Puts an episode with two cameras and two shots in the store. */
export function showEpisode(
  path: string,
  overrides: Partial<ProgramView> = {},
): void {
  const video = programView({
    cameras: [programCamera("cam-a"), programCamera("cam-b")],
    shots: [
      programShot("shot-1", 0, 5, "cam-a"),
      programShot("shot-2", 5, 10, "cam-b"),
    ],
    ...overrides,
  });
  useDawStore.setState({
    projectPath: path,
    project: minimalProject({ project_path: path, video }),
  });
}

export const shownProgram = (): ProgramView => {
  const video = useDawStore.getState().project?.video;
  if (!video) throw new Error("The store holds no Program.");
  return video;
};

let head = 0;

/** Moves the Program and the history head in the store, as an edit, Undo or another window does. */
export function moveProgram(patch: Partial<ProgramView>): string {
  const project = useDawStore.getState().project ?? minimalProject();
  head += 1;
  const head_id = `head-${String(head)}`;
  useDawStore.setState({
    project: {
      ...project,
      video: { ...shownProgram(), ...patch },
      history: {
        ...project.history,
        head_id: parseHistoryEntryId(head_id) ?? project.history.head_id,
      },
    },
  });
  return head_id;
}

/** The crops of a shot or a camera with one aspect's set, or cleared. */
function cropsWith(
  crops: readonly ProgramFramingView[],
  edit: SetCameraFramingPayload | SetShotFramingPayload,
): ProgramFramingView[] {
  const box = boxOf(edit);
  const aspect = box?.aspect ?? edit.clear;
  return [
    ...crops.filter((own) => own.aspect !== aspect),
    ...(box ? [box] : []),
  ];
}

const boxOf = (
  payload: SetCameraFramingPayload | SetShotFramingPayload,
): ProgramFramingView | null =>
  payload.framing ? { cx: 0.5, cy: 0.5, zoom: 1, ...payload.framing } : null;

function applied(type: string, payload: unknown): Partial<ProgramView> {
  const video = shownProgram();
  if (type === "SetCameraFraming") {
    const edit = payload as SetCameraFramingPayload;
    return {
      cameras: video.cameras.map((cam) =>
        cam.id === edit.camera_id
          ? { ...cam, framing: cropsWith(cam.framing, edit) }
          : cam,
      ),
    };
  }
  if (type === "SetShotFraming") {
    const edit = payload as SetShotFramingPayload;
    return {
      shots: video.shots.map((shot) =>
        shot.id === edit.shot_id
          ? {
              ...shot,
              source: edit.framing ? "pinned" : shot.source,
              framing: cropsWith(shot.framing, edit),
            }
          : shot,
      ),
    };
  }
  if (type === "SetVideoColors") {
    const { clear, ...edit } = payload as SetVideoColorsPayload;
    const { text, box, highlight } = clear ? USUAL_VIDEO_COLORS : video.colors;
    return {
      colors: {
        text: edit.text ?? text,
        box: edit.box ?? box,
        highlight: edit.highlight ?? highlight,
      },
    };
  }
  const edit = payload as SetCaptionsPayload;
  return {
    captions: {
      enabled: edit.enabled ?? video.captions.enabled,
      style_id: edit.style_id ?? video.captions.style_id,
      max_lines: edit.max_lines ?? video.captions.max_lines,
    },
  };
}

/** Stands in for `submitDocumentCommand`: the store moves first, then the reply arrives. */
export async function pictureHost(
  _path: string,
  type: string,
  payload: Record<string, unknown> = {},
): Promise<Record<string, unknown>> {
  const history_head_id = moveProgram(applied(type, payload));
  await Promise.resolve();
  return {
    command: { payload: { result: { changed: true } } },
    history_head_id,
  };
}

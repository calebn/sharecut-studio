import type {
  ExportPresetCatalogueResponse,
  ExportPresetResponse,
} from "../types/api.generated";

function row(
  key: ExportPresetResponse["key"],
  spec: ExportPresetResponse["spec"],
  encoder: string,
  muxer: string,
  label: string,
  guidance: string,
): ExportPresetResponse {
  return {
    key,
    spec,
    encoder,
    muxer,
    label,
    guidance,
    available: true,
    unavailable_reason: null,
  };
}

const WAV = row(
  "wav",
  { ext: "wav" },
  "pcm_s16le",
  "wav",
  "WAV",
  "Uncompressed audio for editing and handoff.",
);
const MP3 = row(
  "mp3",
  { ext: "mp3", codec: "libmp3lame", bitrate_kbps: 128 },
  "libmp3lame",
  "mp3",
  "MP3 · 128 kbps",
  "Compressed audio commonly accepted by podcast hosts.",
);
const MP3_RANGE = row(
  "mp3",
  { ext: "mp3", codec: "libmp3lame", bitrate_kbps: 192 },
  "libmp3lame",
  "mp3",
  "MP3 · 192 kbps",
  "Compressed audio for sharing.",
);
const FLAC = row(
  "flac",
  { ext: "flac", codec: "flac" },
  "flac",
  "flac",
  "FLAC · lossless",
  "Smaller lossless file; check your destination's accepted formats.",
);
const M4A = row(
  "m4a",
  { ext: "m4a", codec: "aac", format: "ipod", bitrate_kbps: 128 },
  "aac",
  "ipod",
  "M4A (AAC) · 128 kbps",
  "Compressed AAC in an MP4 audio container; check your podcast host's requirements.",
);

export const EXPORT_PRESETS: ExportPresetCatalogueResponse = {
  deliver: [M4A, FLAC, MP3, WAV],
  bounce: [WAV, MP3_RANGE, M4A],
};

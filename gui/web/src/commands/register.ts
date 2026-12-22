/** Stable entry point for the DAW command registry. Keep registration order here. */
import { registerAfterCutCommands } from "./afterCut";
import { registerChapterCommands } from "./chapters";
import { registerClipBleedCommands } from "./clipBleed";
import { registerCommentCommands } from "./comments";
import { registerDuckingCommands } from "./ducking";
import {
  registerClipboardCommands,
  registerClipMoveCommands,
  registerPrimaryEditingCommands,
} from "./editing";
import { registerEditVerbCommands } from "./editVerbs";
import { registerEnvelopeCommands } from "./envelopes";
import { registerFeedbackCommands } from "./feedbackToast";
import { registerHistoryCommands } from "./history";
import { registerHostCommands } from "./host";
import { registerNavigationCommands } from "./navigation";
import { registerProjectMediaCommands } from "./projectMedia";
import { registerRangeCommands } from "./rangeActions";
import { registerRoomToneBedCommands } from "./roomToneBed";
import { registerSelectTappedWordCommand } from "./selectTappedWord";
import { registerSpeakerMoveLaneSpanCommands } from "./speakerMoveLaneSpan";
import { registerSpeakerSplitCommands } from "./speakerSplit";
import { registerStageHandoffCommand } from "./stageHandoff";
import { registerTopologyExtractCommands } from "./topologyExtract";
import { registerTrackMixCommands } from "./trackMix";
import { registerApplyWordListCommand } from "./transcriptApplyWordList";
import { registerTranscriptIgnoreCommands } from "./transcriptIgnore";
import { registerTranscriptRangeCommands } from "./transcriptRange";
import { registerTranscriptWordCommands } from "./transcriptWord";
import { registerVideoCommands } from "./videoHost";
import { registerVideoReviewCommands } from "./videoReview";
import {
  registerPaletteCommands,
  registerTranscriptViewCommands,
  registerViewCommands,
} from "./view";

export { _resetProjectOpenInFlightForTests } from "./projectMedia";
export { _resetSingleFlightsForTests } from "./singleFlight";
export { _resetTrackMutateChainForTests } from "./trackMutation";

export function registerDawCommands(): void {
  registerClipBleedCommands();
  registerRangeCommands();
  registerAfterCutCommands();
  registerSpeakerMoveLaneSpanCommands();
  registerRoomToneBedCommands();
  registerDuckingCommands();
  registerNavigationCommands();
  registerStageHandoffCommand();
  registerPrimaryEditingCommands();
  registerEditVerbCommands();
  registerSelectTappedWordCommand();
  registerViewCommands();
  registerHistoryCommands();
  registerClipboardCommands();
  registerPaletteCommands();
  registerHostCommands();
  registerProjectMediaCommands();
  registerSpeakerSplitCommands();
  registerTopologyExtractCommands();
  registerTranscriptViewCommands();
  registerClipMoveCommands();
  registerTrackMixCommands();
  registerTranscriptIgnoreCommands();
  registerApplyWordListCommand();
  registerTranscriptRangeCommands();
  registerTranscriptWordCommands();
  registerChapterCommands();
  registerEnvelopeCommands();
  registerFeedbackCommands();
  registerCommentCommands();
  registerVideoCommands();
  registerVideoReviewCommands();
}

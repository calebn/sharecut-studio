// The editor's only door into record/: its store, wire, host room and helpers.

export { clippingGate } from "./alertGates";
export {
  CAMERA_BUSY_COPY,
  CAMERA_DENIED_COPY,
  CAMERA_DESKTOP_DENIED_COPY,
  CAMERA_DESKTOP_PROMPTING_COPY,
  CAMERA_ERROR_COPY,
  CAMERA_GRANT_HINT_COPY,
  CAMERA_LINUX_DESKTOP_DENIED_COPY,
  CAMERA_LOST_COPY,
  CAMERA_PROMPT_SLOW_MS,
  CAMERA_PROMPTING_COPY,
  CAMERA_UNAVAILABLE_COPY,
  type CameraDeviceOption,
  type CameraPermissionStatus,
  type CameraPermissionsNavigator,
  cameraGrantFailed,
  cameraPermissionsQuery,
  cameraVideoConstraints,
  copyForCameraStatus,
  enumerateCameraDevices,
  selectedCameraMissing,
  statusFromCameraError,
  stopCameraTracks,
} from "./cameraPermission";
export { recordingClockMs } from "./clock";
export {
  deviceMic,
  deviceTone,
  hostMicStatus,
  useSheetMic,
} from "./deviceSheet";
export type { VideoArrival } from "./directVideo/arrivals";
export {
  listSharesWithLiveKeys,
  replaceInviteWithLiveKeys,
  roomWithLiveKeys,
  withLiveKeys,
} from "./e2ee/hostLinkKeys";
export {
  answerInviteKeysRequest,
  type InviteKeysRequestMsg,
  isInviteKeysRequest,
} from "./e2ee/inviteKeysResponder";
export {
  type CreateRoomHold,
  createRoomHold,
  liveRoomHold,
  unsavedOf,
} from "./endRoom";
export {
  filterRosterAnnouncement,
  GONE_GUEST_SEEN_MS,
  type GoneGuestNotice,
} from "./goneGuestNotices";
export {
  CREATE_HELD_UNCHECKED,
  END_ROOM_UNCHECKED_REASON,
  earlierRoomEndable,
  landGate,
  moreRoomToneReason,
  otherRoomEndable,
  RECORD_END_RUNNING,
  roomToneRoundLeftMs,
  type StartBlockerItem,
} from "./hostControls";
export { hostRecordsMic } from "./hostRecording";
export {
  useHostRoomContext,
  useHostRoomReader,
  useHostRoomSelector,
} from "./hostRoomContext";
export { hostRoomPhase } from "./hostRoomPhase";
export {
  type HostCamera,
  isHostRecordBusy,
  isHostRecordBusyNow,
  NO_HOST_CAMERA,
  NO_RECORD_ROOM_REASON,
  type RecordRoomStatus,
  recordRoomStatus,
  useRecordHostStore,
} from "./hostStore";
export { submitHostRecordTransport } from "./hostTransport";
export { hostVideoLines } from "./hostVideoCopy";
export { bindRecordHostSend, sendRecordHostCommand } from "./hostWire";
export {
  countsForBadge,
  deletedByLead,
  GROUP_HEADING,
  type GroupRow,
  groupRows,
  type InboxLine,
  inboxDate,
  inboxLines,
  lastCheckedLine,
  REMOVED_GUESTS_HEADING,
  removedInboxLines,
} from "./inboxModel";
export { startBrowserVideoCapture } from "./keeper/browserVideoCapture";
export {
  liveVideoTileColumns,
  localLiveVideoSendCaps,
} from "./keeper/liveVideoPolicy";
export type { PressureParts } from "./keeper/pressureFeed";
export {
  livePictureOffLine,
  lowerRung,
  type PressureReason,
  videoLoadLine,
} from "./keeper/pressureLadder";
export { pictureLines } from "./keeper/smallerPicture";
export { VIDEO_RUNG_SPECS } from "./keeper/videoCapabilities";
export {
  type BrowserVideoCaptureFactories,
  type BrowserVideoCaptureOptions,
  type BrowserVideoCaptureSession,
  type BrowserVideoFragment,
  DEFAULT_FRAGMENT_DURATION_MS,
  type MediaRecorderEventLike,
  type MediaRecorderLike,
  type MediaStreamLike,
  type MediaStreamTrackLike,
  type MediaStreamTrackProcessorLike,
  type VideoEncoderLike,
} from "./keeper/videoCaptureTypes";
export {
  type OpenedCopy,
  type VideoCopy,
  type VideoCopyList,
  videoCopyName,
} from "./keeper/videoCopies";
export type { VideoSegmentFileHandle } from "./keeper/videoFiles";
export {
  type DurableSegmentProgress,
  type SealedSegmentDescriptor,
  type VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
export {
  type CrashableVideoStorage,
  createCrashableVideoStorage,
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
  type OpfsVideoStorageOptions,
  type VideoOpfsWriter,
  type VideoSegmentRecoveryReport,
  type VideoSegmentStorageBackend,
} from "./keeper/videoOpfsWriter";
export {
  deriveLiveCallMetrics,
  type LiveCallNetworkMetrics,
} from "./keeper/videoUploadPacer";
export {
  COMMENTS_CLOSED_REASON,
  HOST_COMMENT_QUEUE_TOKEN,
  liveTakeOpen,
  MARKER_BODY,
  postLiveComment,
} from "./liveCommentQueue";
export {
  type LiveVideo,
  liveVideo,
} from "./liveVideo";
export {
  canRecordLocalRoomVideo,
  type LiveVideoRoomGateInput,
  type MapRoomToLiveVideoInput,
  mapRoomToLiveVideo,
  prefersReducedMotionNow,
  type RoomVideoParticipantOverrides,
  resolveLiveVideoRoomGate,
  roomHasVideoCapability,
  roomViewportDimensions,
} from "./mapRoomToLiveVideo";
export {
  copyForMicStatus,
  HOST_MIC_STILL_WAITING_COPY,
  MIC_PROMPT_SLOW_MS,
  MIC_RETRY_LABEL,
  MIC_SAVED_DEVICE_MISSING_COPY,
} from "./micPermission";
export { emitRecordE2ee, isRecordE2ee } from "./monitor/e2eeBus";
export { emitRecordLive, isRecordLiveFrame } from "./monitor/liveBus";
export {
  setLocalLiveVideo,
  useRemoteLiveVideo,
} from "./monitor/liveVideoBridge";
export type { MeshIceDiagnostics } from "./monitor/mesh";
export type { LiveVideoSendCaps } from "./monitor/meshVideo";
export { emitRecordSignal, isRecordSignal } from "./monitor/signalBus";
export { noteItems } from "./noteItems";
export { participantName } from "./participantName";
export { recordOrSkipPreRoll } from "./preRoll";
export { preRollLeftMs } from "./preRollClock";
export {
  activeGuestLink,
  assertCreateAllowed,
  CreateHeld,
  copyText,
  createdRoomNotes,
  createRecordRoom,
  createRecordRoomAndCopyGuestLink,
  freshHostRows,
  STALE_ROOM_LINKS_WARNING,
} from "./recordLinks";
export {
  anyNeedsAttention,
  attentionCopy,
  canAddBack,
  canOfferLink,
  conflictCause,
  hasRecoveryTakes,
  isPlacementConflict,
  LATE_PLACEMENT_NOTE,
  liveRoomToneAsks,
  newestEnded,
  owesAudio,
  RECOVERY_LABEL,
  RECOVERY_POLL_MS,
  receivedCopy,
  recoveryDetail,
  recoveryEvents,
  recoveryInstructions,
  recoveryName,
  type ShownStatus,
  sessionOwesAudio,
  sessionsOwingAudio,
  shownStatus,
  showsRecoveryStatus,
} from "./recoveryModel";
export { roomAlerts } from "./roomAlerts";
export {
  cantHearGroups,
  cantHearIdGroups,
  HOST_PARTICIPANT_ID,
  roomPeople,
  staleLinkNames,
} from "./roomPeople";
export { type RoomToneDelivery, type RoomToneStatus } from "./roomTone";
export {
  ROOM_TONE_ASKED_TOAST,
  ROOM_TONE_KEEP_LABEL,
  ROOM_TONE_USE_NEW_LABEL,
  type RoomToneAskView,
  type RoomToneState,
  roomToneAskCopy,
  roomToneAskOf,
  roomToneStateOf,
} from "./roomToneAsk";
export { announceRoomToneAsks } from "./roomToneAskToast";
export { StorageHeadroomWarning } from "./StorageHeadroomWarning";
export { SAVE_STATE_COPY, type SegmentAckRow } from "./saveStatus";
export {
  recordedUntilLines,
  removedName,
  removedPersonLabel,
  sessionVideoLines,
  type UnusedGroup,
  unusedVideoGroups,
} from "./sessionVideo";
export {
  type StartPrompt,
  startPromptFor,
  uncoveredPendingIds,
} from "./startPrompt";
export { clippingFromRows, peerClipCounts } from "./takeClippingRows";
export { askedForMs } from "./takeCoverage";
export { type TakeInput, takeInputs } from "./takeInputs";
export {
  type CaptureHealth,
  HEARING_COPY,
  type InboxItem,
  type LandConflictMode,
  type LandConflictReason,
  LOCAL_KEEPER_COPY,
  RECORD_ROOM_RECONNECTING_COPY,
  type RecordRoomState,
  type RecordSessionParticipant,
  type RecordSessionSummary,
  type RecordSnapshot,
  type RecoveryLink,
  type RecoveryStatus,
  ROOM_TONE_CAPTURING_COPY,
  ROOM_TONE_DEVICE_COPY,
  ROOM_TONE_NOT_READY_COPY,
  ROOM_TONE_PROMPT_COPY,
  ROOM_TONE_TOO_LOUD_COPY,
  type SessionTarget,
} from "./types";
export { UploadStatus } from "./UploadStatus";
export { isAudioUploadPriorityActive } from "./upload/useRecordUpload";
export type { GuestVideoUploader } from "./upload/videoSegmentUpload";
export { useAudioReserve } from "./useAudioReserve";
export {
  type UseCameraPermissionOptions,
  type UseCameraPermissionResult,
  useCameraPermission,
} from "./useCameraPermission";
export { useEndRoom } from "./useEndRoom";
export { useGoneGuestNotices } from "./useGoneGuestNotices";
export { useHostRecordRecovery } from "./useHostRecordRecovery";
export {
  type HostRoom,
  type RecordRoomLookup,
  useHostRoom,
} from "./useHostRoom";
export { useHostVideoRecording } from "./useHostVideoRecording";
export {
  stoppedInTake,
  useHostVideoAlert,
  useHostVideoTrouble,
} from "./useHostVideoTrouble";
export { useInputPeakDb } from "./useInputPeakDb";
export {
  useDisplayedSessions,
  useLastEndedSession,
} from "./useLastEndedSession";
export { useMutedSpeech } from "./useMutedSpeech";
export { useOpenSessionName } from "./useOpenSessionName";
export {
  type LocalLiveVideoMode,
  type ParticipantAdmissionReason,
  type RecordLiveVideoModel,
  type RecordPreflightWarning,
  type UseRecordLiveVideoOptions,
  useRecordLiveVideo,
} from "./useRecordLiveVideo";
export { useRecordSessionFeed } from "./useRecordSessionFeed";
export { useRoomLiveVideoCapable } from "./useRoomLiveVideoCapable";
export {
  usePreRollAnnouncement,
  useRoomToneAnnouncement,
} from "./useRoomToneAnnouncement";
export {
  useHostRosterAnnouncer,
  useLookingInAnnouncer,
} from "./useRosterAnnouncer";
export {
  type SfuCameraTile,
  type SfuVideoWants,
  useSfuVideoWants,
} from "./useSfuVideoWants";
export { useTakeAnnouncement } from "./useTakeAnnouncement";
export {
  type UseVideoKeeperCaptureOptions,
  type UseVideoKeeperCaptureResult,
  useVideoKeeperCapture,
  type VideoKeeperStatus,
  type VideoKeeperStorageMode,
  type VideoRecoveryDescriptor,
  type VideoSegmentUploadHandler,
} from "./useVideoKeeperCapture";
export { useVideoPressure } from "./useVideoPressure";
export { useVideoReport } from "./useVideoReport";
export { videoLeftOf } from "./videoLeft";
export {
  type AcquiredWakeLockHandle,
  acquireScreenWakeLock,
  type BatteryManagerLike,
  defaultBrowserVideoAdapter,
  estimateVideoBytesForTake,
  MP4_MEDIARECORDER_CANDIDATES,
  probeVideoPreflight,
  type VideoPreflightBrowserAdapter,
  type VideoPreflightOptions,
  type VideoPreflightReport,
  type WakeLockAdapter,
  type WakeLockSentinelLike,
} from "./videoPreflight";
export {
  NO_VIDEO_SEND,
  parkedVideoSend,
  type VideoSendSummary,
  videoLostLine,
  videoSendSummary,
} from "./videoSendStatus";

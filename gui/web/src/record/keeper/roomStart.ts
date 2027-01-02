import { recordingMsAt } from "../clock";
import type { TakeState } from "../types";
import { KEEPER_GAP_MS } from "./captureGap";
import { permitsWhole } from "./permitted";

/** Words the room said closer together than this may have been held up together. */
const WORDS_APART_MS = 3_000;

/** What the page last heard of a take: the room's wall clock, and its own as it heard it. */
export type RoomWord = { take: TakeState; roomMs: number; heardAt: number };

/**
 * Where a file's sound began, on the room's wall clock. Each word from the room dates
 * it: the room's time less the age of the sound. A word that was held up makes the
 * sound look older than it is, so the latest start is the best one.
 */
export class RoomStart {
  private readonly afterGap: boolean;
  /** This computer's clock at the first sample. */
  private at: number;
  private take: TakeState;
  /** The room's clock at the last word: how far its pauses are known. */
  private saidMs: number;
  private startMs: number;
  /** Where each word puts the start. The first is the last one before the sound. */
  private words: { saidMs: number; startMs: number }[];
  /**
   * Two words agree on the start. It stays, unless two agree on a later one. Until then
   * this computer's clock may have been set, or the words may be old ones that were held
   * up with the page.
   */
  private sure = false;

  /**
   * `afterGap`: this computer's clock may have been set since the word was heard, so the
   * word can confirm a start but doesn't set it.
   */
  constructor(
    at: number,
    { take, roomMs, heardAt }: RoomWord,
    afterGap: boolean,
  ) {
    this.afterGap = afterGap;
    this.at = at;
    this.take = take;
    this.saidMs = roomMs;
    this.startMs = Math.round(roomMs + at - heardAt);
    this.words = [{ saidMs: roomMs, startMs: this.startMs }];
  }

  /** A short source gap leaves the capture clock intact. Keep the same room
   * observations so a delayed Stop cannot move only the later file earlier. */
  resumeAt(at: number): RoomStart {
    return this.after(Math.round(at - this.at));
  }

  /** The start of the file that goes on after `soundMs` of this one. */
  after(soundMs: number): RoomStart {
    const { take, saidMs } = this;
    const at = this.at + soundMs;
    const word = { take, roomMs: saidMs, heardAt: at };
    const next = new RoomStart(at, word, this.afterGap);
    next.startMs = this.startMs + soundMs;
    next.words = this.words.map((word) => ({
      ...word,
      startMs: word.startMs + soundMs,
    }));
    next.sure = this.sure;
    return next;
  }

  /**
   * Follows this computer's clock when it is set back, by `backMs` if that is known:
   * the `soundMs` of the file ended by `endAt`. Answers by how much it was set back.
   */
  follow(
    endAt: number,
    soundMs: number,
    backMs = this.at + soundMs - endAt,
  ): number {
    if (this.at + soundMs - endAt < KEEPER_GAP_MS) return 0;
    this.at -= backMs;
    return backMs;
  }

  hear({ take, roomMs, heardAt }: RoomWord, soundMs: number): void {
    this.take = take;
    this.saidMs = roomMs;
    // It is at least as old as it is long, whatever this computer's clock says.
    const age = Math.max(heardAt - this.at, soundMs);
    const word = { saidMs: roomMs, startMs: Math.round(roomMs - age) };
    if (this.sure && word.startMs < this.startMs + KEEPER_GAP_MS) return;
    this.words.push(word);
    const setting = this.words.slice(this.afterGap ? 1 : 0);
    const best = Math.max(...setting.map((w) => w.startMs));
    const near = this.words.filter(
      (w) => Math.abs(w.startMs - best) < KEEPER_GAP_MS,
    );
    if (
      near.includes(word) &&
      near.some((w) => roomMs - w.saidMs >= WORDS_APART_MS)
    ) {
      this.sure = true;
      this.startMs = Math.max(...near.map((w) => w.startMs));
    } else if (!this.sure) this.startMs = best;
  }

  get captureTime() {
    return this.at;
  }
  get pendingWallMs() {
    return this.afterGap && !this.sure ? this.words[0]!.startMs : this.startMs;
  }
  permitted(participant: string, soundMs: number, upper = this.startMs) {
    return permitsWhole(
      this.take,
      participant,
      this.startMs,
      Math.min(upper + soundMs, this.take.stopped_wall_ms ?? Infinity),
    );
  }
  needsHistory(soundMs: number, latestMs = this.pendingWallMs) {
    if (this.take.stopped_wall_ms == null && this.saidMs < latestMs + soundMs)
      return true;
    return this.take.pauses.some(
      (p) =>
        p.resume_wall_ms != null &&
        p.resume_wall_ms > this.startMs &&
        p.resume_wall_ms < latestMs + soundMs,
    );
  }
  get wallMs() {
    return this.startMs;
  }
  // A known room boundary takes precedence over duration drift tolerance.
  // Leave a missed, completed pause to reconciliation with the Resume time.
  capturedPrefix(soundMs: number, lastMs?: number) {
    const { pauses, stopped_wall_ms: stop } = this.take;
    const at = Math.max(this.startMs, (lastMs ?? 0) - soundMs);
    let end = Math.min(at + soundMs, stop ?? Infinity);
    for (const pause of pauses) {
      if ((pause.resume_wall_ms ?? Infinity) >= end)
        end = Math.min(end, pause.pause_wall_ms);
    }
    return Math.max(0, end - at);
  }

  get joinOffsetMs(): number {
    return recordingMsAt(this.take, this.startMs);
  }

  /**
   * No later word can tell more: the start is sure and the pauses are known to the end
   * of the sound, or the take is over.
   */
  settled(soundMs: number): boolean {
    return (
      this.take.stopped_wall_ms != null ||
      (this.sure && this.saidMs >= this.startMs + soundMs)
    );
  }

  /** A pause that is over lies in the file, so what comes after Resume is late in it. */
  isLate(soundMs: number): boolean {
    const { take, startMs } = this;
    const live =
      take.stopped_wall_ms == null &&
      take.pauses.every((pause) => pause.resume_wall_ms != null);
    const endMs = this.joinOffsetMs + soundMs;
    return (
      this.sure &&
      live &&
      endMs - recordingMsAt(take, startMs + soundMs) >= KEEPER_GAP_MS
    );
  }

  /**
   * How much of the sound comes before the pause or the Stop during which it ends. All
   * of it while the start is unsure, or when it may end after Resume. A sound card that
   * runs a little fast is no reason to cut at Stop.
   */
  onRecordMs(soundMs: number): number {
    if (!this.sure) return soundMs;
    const { pauses, stopped_wall_ms } = this.take;
    let endMs = this.startMs + soundMs;
    if (stopped_wall_ms != null && endMs - stopped_wall_ms >= KEEPER_GAP_MS) {
      endMs = stopped_wall_ms;
    }
    const pause = pauses.find(
      ({ pause_wall_ms, resume_wall_ms }) =>
        pause_wall_ms < endMs &&
        (resume_wall_ms ?? Number.POSITIVE_INFINITY) - endMs >= KEEPER_GAP_MS,
    );
    return Math.max(0, (pause?.pause_wall_ms ?? endMs) - this.startMs);
  }
}

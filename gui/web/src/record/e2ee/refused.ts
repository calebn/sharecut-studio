/**
 * A track encryption refused at runtime: the transform couldn't be put on it,
 * or the codec agreed for it can't be sealed. The track is neither sent nor
 * played; the monitor reports it, and a guest's page tells the host
 * (`encrypt-failed`, #6557). Other errors are no such refusal.
 */
export class E2eeRefusedError extends Error {
  override readonly name = "E2eeRefusedError";
}

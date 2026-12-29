/* Portable session core of the sc_ffmpeg_* ABI; the FFmpeg side implements sc_glue_*. */
#ifndef SC_FFMPEG_CORE_H
#define SC_FFMPEG_CORE_H

#include <stdint.h>
#include <stdio.h>

#define SC_EXPORT __attribute__((visibility("default")))

SC_EXPORT int sc_ffmpeg_abi_version(void);
/* A static NUL-terminated string, never NULL, never freed, the same for the life of the process; thread-safe.
   1 to 128 bytes of [A-Za-z0-9._+-]: the FFmpeg release, then a digest of this build's inputs. "unknown" when
   the build could not compute one (scripts/ios/build_ffmpeg.sh passes -DSC_BUILD_ID). */
SC_EXPORT const char *sc_ffmpeg_build_id(void);
SC_EXPORT int64_t sc_ffmpeg_start(int argc, const char *const *argv, int in_fd, int out_fd, int err_fd);
SC_EXPORT int sc_ffmpeg_wait(int64_t session);
SC_EXPORT void sc_ffmpeg_cancel(int64_t session);

/* Limits: two overlapping sessions must not be given the same pipe, and a thread of a finished
   session must not call the tool's exit path later. */

FILE *sc_out(void);
FILE *sc_err(void);
void sc_tool_exit(int code) __attribute__((noreturn));

/* sc_out and sc_err are the session's streams; after cancel (or a non-owner sc_tool_exit) they
   become the discard stream. sc_tool_exit unwinds by siglongjmp on the worker thread and ends
   any other thread. */

/* sc_glue_run runs on the single worker thread. argv is NULL-terminated and owned by the core.
   The core clamps the return value: outside 0..255 becomes 1. */
int sc_glue_run(int tool, int argc, char **argv);

/* sc_glue_reset runs with the core lock held: keep it quick. sc_glue_interrupt may run with or
   without the lock, from the cancel path or from a non-owner sc_tool_exit, concurrently with
   sc_glue_run: it must be async-safe. Neither may call back into the core (sc_ffmpeg_*, sc_out,
   sc_err, sc_tool_exit). */
void sc_glue_reset(void);
void sc_glue_interrupt(void);

#endif

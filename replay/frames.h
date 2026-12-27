#pragma once

#include <SDL.h>
#include "FNA3D.h"

/* The decoder must agree with the pinned FNA3D command layout. */
#define CR_MANIFEST "CelesteRender 1\nfirst %u\nframes %u\nbytes %llu\ncrc32 %08x\n"

int CR_ParseUint(const char *text, Uint32 *value);
int CR_MakeDirectory(const char *path);
SDL_RWops *CR_Open(const char *directory, const char *name, const char *mode);
SDL_RWops *CR_OpenFrame(const char *directory, const char *kind, Uint32 frame, const char *mode);
Uint8 *CR_ReadFrame(FNA3D_Device *device, int *w, int *h);
int CR_SaveFrame(const char *directory, const char *kind, Uint32 frame, int w, int h, Uint8 *pixels);

/* Only the instrumented library calls these. */
int CR_BeginCapture(void);
void CR_WriteCommands(const void *data, Uint32 length);
int CR_CapturePresent(FNA3D_Device *device, Uint8 endMark);
void CR_CancelCapture(void);

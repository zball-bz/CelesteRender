#pragma once
#include "frames.h"

typedef struct {
    const char *input, *output;
    Uint32 first, count, present;
    Uint32 tolerance, checked, failures, peak;
    Uint32 frame;
    int single, show, dumpAll;
    SDL_RWops *report;
} CR_Replay;

int CR_Play(CR_Replay *run, SDL_RWops *stream);
int CR_CheckFrame(CR_Replay *run, FNA3D_Device *device, SDL_Window *window);

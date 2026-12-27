#pragma once
#include "passes.h"

typedef struct {
    const char *input, *output;
    Uint32 first, count, present;
    Uint32 tolerance, checked, failures, peak;
    Uint32 frame;
    int single, show, dumpAll;
    SDL_RWops *report;
    CR_Passes *passes;
    SDL_RWops *references, *passReport;
    const char *passFilter;
    Uint32 attachments, seen, passChecked, passFailed;
    double atol, rtol, maxByteError, maxFloatError;
    int framesOnly;
} CR_Replay;

int CR_Play(CR_Replay *run, SDL_RWops *stream);
int CR_CheckFrame(CR_Replay *run, FNA3D_Device *device, SDL_Window *window);
int CR_CheckAttachment(void *user, FNA3D_Device *device, FNA3D_Texture *texture,
    const CR_Attachment *info, int length);
int CR_PassesComplete(CR_Replay *run);
#define CR_REPORT_FIELDS CR_CSV_FIELDS ",mae,max_error,changed_pixels,pixels_over_tolerance,nonfinite_channels" \
    ",first_x,first_y,first_channel,expected,actual\n"

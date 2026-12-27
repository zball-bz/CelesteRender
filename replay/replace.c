#include <mojoshader.h>
#include "replay.h"

#include <stdio.h>

int CR_InitReplacement(CR_Replay *run, FNA3D_Device *device)
{
    if (!run->computeDown4) return 1;
    CR_Result status = CR_InitDown4(&run->down4, device, !run->copyDown4);
    if (status != CR_OK) {
        fprintf(stderr, "Cannot start Vulkan Down4 replacement (CR_Result %d)\n", status);
        return 0;
    }
    if (run->output) {
        static const char header[] = "frame,present,command_offset,src_width,src_height,dst_width,dst_height,route\n";
        run->dispatchReport = CR_Open(run->output, "down4.csv", "wb");
        if (!run->dispatchReport ||
            SDL_RWwrite(run->dispatchReport, header, 1, sizeof(header) - 1) != sizeof(header) - 1) return 0;
    }
    return 1;
}

/* Match the actual reduce effect contract, not a hard-coded pass ordinal.
 * Inspect parameters while they still hold the recorded ApplyEffect values. */
static int extent(const MOJOSHADER_effect *effect, const char *name, uint32_t *w, uint32_t *h)
{
    for (int i = 0; i < effect->param_count; i++) {
        const MOJOSHADER_effectValue *v = &effect->params[i].value;
        if (v->name && !SDL_strcmp(v->name, name) && v->value_count >= 2) {
            float x = v->valuesF[0], y = v->valuesF[1];
            if (!(x >= 1 && y >= 1 && x <= 65536 && y <= 65536)) return 0;
            *w = (uint32_t) x;
            *h = (uint32_t) y;
            return x == *w && y == *h;
        }
    }
    return 0;
}

int CR_SelectEffect(CR_Replay *run, const MOJOSHADER_effect *effect, uint32_t pass)
{
    const char *name = effect->current_technique ? effect->current_technique->name : NULL;
    CR_Technique(run->passes, name);
    run->replaceDraw = 0;
    if (!run->computeDown4 || !name || SDL_strcmp(name, "Down4")) return 1;
    CR_Extent4 *size = &run->size;
    if (pass || effect->technique_count != 2 || !effect->techniques[0].name ||
        SDL_strcmp(effect->techniques[0].name, "SkyPrep") ||
        !extent(effect, "SourceSize", &size->srcWidth, &size->srcHeight) ||
        !extent(effect, "TargetSize", &size->dstWidth, &size->dstHeight)) {
        fprintf(stderr, "Unexpected Down4 shader contract at present %u\n", run->present);
        return 0;
    }
    run->replaceDraw = 1;
    return 1;
}

static int selected(const CR_Replay *run)
{
    return run->present >= run->first && (!run->single || run->present - run->first == run->frame);
}

int CR_ReplaceDraw(CR_Replay *run, Uint64 command, FNA3D_PrimitiveType primitive, int count, int targets)
{
    if (!run->source || primitive != FNA3D_PRIMITIVETYPE_TRIANGLELIST || count != 2 || targets != 1) {
        fprintf(stderr, "Down4 requires s3, a single target and a fullscreen quad at present %u\n", run->present);
        return 0;
    }
    int copied = 0;
    CR_Result status = CR_RunDown4(&run->down4, run->source, &run->size, &copied);
    if (status != CR_OK) {
        fprintf(stderr, "Down4 dispatch failed at present %u, command %llu (CR_Result %d)\n",
            run->present, (unsigned long long) command, status);
        return 0;
    }
    if (selected(run)) {
        run->replaced++;
        run->copies += copied;
        if (run->dispatchReport) {
            char row[160];
            int n = snprintf(row, sizeof(row), "%u,%u,%llu,%u,%u,%u,%u,%s\n", run->present - run->first,
                run->present, (unsigned long long) command, run->size.srcWidth, run->size.srcHeight,
                run->size.dstWidth, run->size.dstHeight, copied ? "copy" : "direct");
            if (n <= 0 || (size_t) n >= sizeof(row) || SDL_RWwrite(run->dispatchReport, row, 1, n) != (size_t) n)
                return 0;
        }
    }
    return 1;
}

int CR_ReplacementComplete(CR_Replay *run)
{
    if (!run->computeDown4) return 1;
    if (!run->replaced || (run->passes && run->replaced != run->down4Outputs)) {
        fprintf(stderr, "Down4 coverage error: %u dispatches, %u reference outputs in selected frames\n",
            run->replaced, run->down4Outputs);
        return 0;
    }
    printf("Down4: dispatches=%u direct=%u copies=%u\n",
        run->replaced, run->replaced - run->copies, run->copies);
    return 1;
}

#include "replay.h"
#include "FNA3D_Image.h"
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int read_png(void *ctx, char *buffer, int size)
{
    return (int) SDL_RWread((SDL_RWops *) ctx, buffer, 1, size);
}

static void skip_png(void *ctx, int size)
{
    SDL_RWseek((SDL_RWops *) ctx, size, RW_SEEK_CUR);
}

static int eof_png(void *ctx)
{
    SDL_RWops *file = ctx;
    return SDL_RWtell(file) >= SDL_RWsize(file);
}

static Uint8 *load_reference(const CR_Replay *run, int width, int height)
{
    SDL_RWops *file = CR_OpenFrame(run->input, "reference", run->present, "rb");
    if (!file) return NULL;
    int w = 0, h = 0, len = 0;
    Uint8 *image = FNA3D_Image_Load(read_png, skip_png, eof_png, file, &w, &h, &len, -1, -1, 0);
    SDL_RWclose(file);
    if (!image || w != width || h != height || len != width * height * 4) {
        if (image) FNA3D_Image_Free(image);
        SDL_SetError("Reference is %dx%d; replay is %dx%d", w, h, width, height);
        return NULL;
    }
    return image;
}

int CR_CheckFrame(CR_Replay *run, FNA3D_Device *device, SDL_Window *window)
{
    Uint32 frame = run->present;
    if (frame < run->first || (run->single && frame - run->first != run->frame)) return 1;
    if (run->show) {
        char title[112];
        SDL_snprintf(title, sizeof(title), "CelesteRender | frame %u / %u | present %u",
            frame - run->first, run->count - 1, frame);
        SDL_SetWindowTitle(window, title);
        if (!run->checked) SDL_ShowWindow(window);
    }

    int w, h;
    Uint8 *actual = CR_ReadFrame(device, &w, &h);
    Uint8 *expected = actual ? load_reference(run, w, h) : NULL;
    if (!expected) {
        fprintf(stderr, "Cannot compare present %u: %s\n", frame, SDL_GetError());
        SDL_free(actual);
        return 0;
    }

    Uint64 sum = 0;
    Uint32 peak = 0, changed = 0, over = 0;
    for (int i = 0; i < w * h * 4; i += 4) {
        Uint32 pixel = 0;
        for (int c = 0; c < 3; c++) {
            Uint32 delta = (Uint32) abs(actual[i + c] - expected[i + c]);
            sum += delta;
            pixel = SDL_max(pixel, delta);
            /* Reuse the reference buffer for an amplified visualization. */
            expected[i + c] = (Uint8) SDL_min(255u, delta * 8);
        }
        peak = SDL_max(peak, pixel);
        if (pixel) changed++;
        if (pixel > run->tolerance) over++;
    }

    int ok = 1;
    double mae = sum / (3.0 * w * h);
    if (run->report) {
        char row[192];
        int len = snprintf(row, sizeof(row), "%u,%u,%d,%d,%.9f,%u,%u,%u\n",
            frame - run->first, frame, w, h, mae, peak, changed, over);
        ok = SDL_RWwrite(run->report, row, 1, len) == (size_t) len;
        if (over || run->dumpAll) ok &= CR_SaveFrame(run->output, "actual", frame, w, h, actual);
        if (over) ok &= CR_SaveFrame(run->output, "diff", frame, w, h, expected);
    }
    FNA3D_Image_Free(expected);
    SDL_free(actual);
    if (!ok) {
        fprintf(stderr, "Could not write report for present %u: %s\n", frame, SDL_GetError());
        return 0;
    }
    if (over) {
        if (!run->failures) {
            fprintf(stderr, "First mismatch: frame %u (present %u), %u pixels over %u, peak %u, RGB MAE %.9f\n",
                frame - run->first, frame, over, run->tolerance, peak, mae);
        }
        run->failures++;
    }
    run->checked++;
    run->peak = SDL_max(run->peak, peak);
    return 1;
}

static SDL_RWops *open_verified(const char *directory, const char *name, unsigned long long bytes, Uint32 checksum)
{
    SDL_RWops *ops = CR_Open(directory, name, "rb");
    if (!ops || (Uint64) SDL_RWsize(ops) != bytes) {
        if (ops) SDL_RWclose(ops);
        fprintf(stderr, "Missing or truncated %s (expected %llu bytes)\n", name, bytes);
        return NULL;
    }
    Uint32 crc = 0;
    Uint8 buffer[65536];
    while (bytes > 0) {
        size_t n = (size_t) SDL_min(bytes, sizeof(buffer));
        if (SDL_RWread(ops, buffer, 1, n) != n) break;
        crc = SDL_crc32(crc, buffer, n);
        bytes -= n;
    }
    if (bytes || crc != checksum || SDL_RWseek(ops, 0, RW_SEEK_SET) != 0) {
        fprintf(stderr, "%s failed integrity check\n", name);
        SDL_RWclose(ops);
        return NULL;
    }
    return ops;
}

/* Validate both streams before feeding any commands to the FNA3D decoder. */
static SDL_RWops *open_commands(CR_Replay *run)
{
    char text[256];
    unsigned long long bytes = 0, passBytes = 0;
    Uint32 checksum = 0, passCrc = 0;
    SDL_RWops *manifest = CR_Open(run->input, "manifest.txt", "rb");
    if (!manifest) {
        fprintf(stderr, "Missing manifest.txt: invalid or unfinished capture\n");
        return NULL;
    }
    size_t len = SDL_RWread(manifest, text, 1, sizeof(text) - 1);
    Sint64 size = SDL_RWsize(manifest);
    SDL_RWclose(manifest);
    text[len] = 0;
    int consumed = 0;
    int version = 0;
    if (sscanf(text, CR_MANIFEST_V3 "%n", &run->first, &run->count, &bytes, &checksum,
        &run->attachments, &passBytes, &passCrc, &run->gpuOps, &consumed) == 8) version = 3;
    else if (sscanf(text, CR_MANIFEST_V2 "%n", &run->first, &run->count, &bytes, &checksum,
        &run->attachments, &passBytes, &passCrc, &consumed) == 7) version = 2;
    else if (sscanf(text, CR_MANIFEST "%n", &run->first, &run->count, &bytes, &checksum, &consumed) == 4)
        version = 1;
    if (!version || size != (Sint64) len || consumed != (int) len || !run->count ||
        run->first > UINT32_MAX - run->count || !bytes || (version == 3 && !run->gpuOps) ||
        (version == 2 && !run->attachments) || (!run->attachments && (passBytes || passCrc)) ||
        passBytes / sizeof(CR_Attachment) < run->attachments) {
        fprintf(stderr, "Invalid or unsupported trace manifest\n");
        return NULL;
    }
    if (run->single && run->frame >= run->count) {
        fprintf(stderr, "Frame %u is outside [0, %u)\n", run->frame, run->count);
        return NULL;
    }
    if (run->passFilter && !run->attachments) {
        fprintf(stderr, "--pass requires a capture recorded with --passes\n");
        return NULL;
    }
    if (run->attachments) {
        run->references = open_verified(run->input, "passes.bin", passBytes, passCrc);
        if (!run->references) return NULL;
        if (!run->framesOnly) {
            run->passes = CR_NewPasses(run->first, CR_CheckAttachment, run);
            if (!run->passes) return NULL;
        }
    }
    return open_verified(run->input, "commands.bin", bytes, checksum);
}

static int parse_threshold(const char *text, double *result)
{
    char *end;
    errno = 0;
    *result = strtod(text, &end);
    return end != text && !*end && !errno && isfinite(*result) && *result >= 0;
}

static int usage(void)
{
    fprintf(stderr, "Usage: celesterender-replay TRACE_DIR [--driver Vulkan|D3D11|OpenGL] "
        "[--show] [--frame N] [--pass N|NAME | --frames-only] [--tolerance 0..255] "
        "[--compute-down4 | --compute-down4-copy] "
        "[--float-atol N] [--float-rtol N] [--out NEW_DIR [--dump-all]]\n"
        "Frames are zero-based relative to the first reference. --show waits for a key at the end.\n"
        "Pass numbers restart at 0 per present. A pass filter still checks the final frame.\n"
        "Exit: 0 match, 1 pixel mismatch, 2 invalid input or replay error.\n");
    return 2;
}

int main(int argc, char **argv)
{
    CR_Replay run = {0};
    const char *driver = "Vulkan";
    if (argc < 2) return usage();
    if (SDL_strcmp(argv[1], "--help") == 0) { usage(); return 0; }
    run.input = argv[1];
    for (int i = 2; i < argc; i++) {
        const char *arg = argv[i];
        if (!SDL_strcmp(arg, "--show")) { run.show = 1; continue; }
        if (!SDL_strcmp(arg, "--dump-all")) { run.dumpAll = 1; continue; }
        if (!SDL_strcmp(arg, "--frames-only")) { run.framesOnly = 1; continue; }
        if (!SDL_strcmp(arg, "--compute-down4") || !SDL_strcmp(arg, "--compute-down4-copy")) {
            if (run.computeDown4) return usage();
            run.computeDown4 = 1;
            run.copyDown4 = !SDL_strcmp(arg, "--compute-down4-copy");
            continue;
        }
        if (i + 1 == argc) return usage();
        const char *value = argv[++i];
        if (!SDL_strcmp(arg, "--driver")) driver = value;
        else if (!SDL_strcmp(arg, "--out")) run.output = value;
        else if (!SDL_strcmp(arg, "--pass")) run.passFilter = value;
        else if (!SDL_strcmp(arg, "--float-atol")) {
            if (!parse_threshold(value, &run.atol)) return usage();
        } else if (!SDL_strcmp(arg, "--float-rtol")) {
            if (!parse_threshold(value, &run.rtol)) return usage();
        } else if (!SDL_strcmp(arg, "--frame")) {
            if (!CR_ParseUint(value, &run.frame)) return usage();
            run.single = 1;
        } else if (!SDL_strcmp(arg, "--tolerance")) {
            if (!CR_ParseUint(value, &run.tolerance) || run.tolerance > 255) return usage();
        } else return usage();
    }
    if ((run.dumpAll && !run.output) || (run.framesOnly && run.passFilter)) return usage();
    if (run.computeDown4 && SDL_strcasecmp(driver, "Vulkan")) return usage();
    if (SDL_strcasecmp(driver, "Vulkan") && SDL_strcasecmp(driver, "D3D11") && SDL_strcasecmp(driver, "OpenGL"))
        return usage();

    SDL_SetMainReady();
    SDL_SetHintWithPriority("FNA3D_DISABLE_TRACING", "1", SDL_HINT_OVERRIDE);
    SDL_SetHintWithPriority("FNA3D_FORCE_DRIVER", driver, SDL_HINT_OVERRIDE);
    int result = 2;
    SDL_RWops *stream = open_commands(&run);
    if (!stream) goto done;
    if (run.gpuOps && (SDL_strcasecmp(driver, "Vulkan") || run.computeDown4)) {
        fprintf(stderr, "A native compute trace requires Vulkan and already contains its dispatches\n");
        goto done;
    }
    if (SDL_Init(SDL_INIT_VIDEO) < 0) {
        fprintf(stderr, "SDL video initialization failed: %s\n", SDL_GetError());
        goto done;
    }
    if (run.output) {
        static const char header[] = "frame,present,width,height,mae_rgb,max_error,changed_pixels,pixels_over_tolerance\n";
        if (!CR_MakeDirectory(run.output) ||
            !(run.report = CR_Open(run.output, "frames.csv", "wb")) ||
            SDL_RWwrite(run.report, header, 1, sizeof(header) - 1) != sizeof(header) - 1) {
            fprintf(stderr, "Cannot create output; specify a new directory with an existing parent\n");
            goto done;
        }
        static const char passHeader[] = CR_REPORT_FIELDS;
        if (run.passes && (!(run.passReport = CR_Open(run.output, "passes.csv", "wb")) ||
            SDL_RWwrite(run.passReport, passHeader, 1, sizeof(passHeader) - 1) != sizeof(passHeader) - 1)) {
            fprintf(stderr, "Cannot create pass report\n");
            goto done;
        }
    }
    if (!CR_Play(&run, stream) || run.checked != (run.single ? 1 : run.count) ||
        ((!run.single || run.frame + 1 == run.count) && run.executedOps != run.gpuOps) ||
        !CR_PassesComplete(&run) || !CR_ReplacementComplete(&run)) {
        fprintf(stderr, "Replay did not complete (checked %u frames)\n", run.checked);
        goto done;
    }
    result = run.failures || run.passFailed ? 1 : 0;
    if (run.gpuOps) printf("Native compute: ops=%u dispatches=%u\n", run.executedOps, run.recordedDispatches);
    if (run.passes) {
        printf("Pass outputs: checked=%u failed=%u max_byte_error=%.9g max_float_error=%.9g atol=%.9g rtol=%.9g\n",
            run.passChecked, run.passFailed, run.maxByteError, run.maxFloatError, run.atol, run.rtol);
    }
    printf("%s driver=%s checked=%u failed=%u max_error=%u tolerance=%u\n",
        result ? "FAIL" : "PASS", driver, run.checked, run.failures, run.peak, run.tolerance);
done:
    if (run.report && SDL_RWclose(run.report) != 0) result = 2;
    if (run.passReport && SDL_RWclose(run.passReport) != 0) result = 2;
    if (run.dispatchReport && SDL_RWclose(run.dispatchReport) != 0) result = 2;
    SDL_free(run.ids);
    CR_FreePasses(run.passes);
    if (run.references) SDL_RWclose(run.references);
    if (stream) SDL_RWclose(stream);
    SDL_Quit();
    return result;
}

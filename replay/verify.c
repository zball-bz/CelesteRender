#include "replay.h"

#include <math.h>
#include <stdio.h>

typedef struct {
    double sum, peak, expected, actual;
    Uint32 changed, over, nonfinite;
    int x, y, channel;
} Errors;

/* Binary16, including subnormals, signed zero and non-finite values. */
static double half_value(Uint16 bits)
{
    int exponent = (bits >> 10) & 31;
    int fraction = bits & 1023;
    double sign = (bits & 0x8000) ? -1.0 : 1.0;
    if (exponent == 31) return fraction ? NAN : sign * INFINITY;
    if (!exponent) return sign * fraction / 16777216.0;
    return sign * ldexp(1024 + fraction, exponent - 25);
}

static double sample(const Uint8 *pixels, int index, int bytes)
{
    if (bytes == 1) return pixels[index];
    if (bytes == 2) {
        Uint16 bits;
        SDL_memcpy(&bits, pixels + index * 2, 2);
        return half_value(bits);
    }
    float value;
    SDL_memcpy(&value, pixels + index * 4, 4);
    return value;
}

/* Native data is authoritative. Only the optional diff is mapped to 8 bits. */
static Errors compare(const CR_Replay *run, const CR_Attachment *info,
    const Uint8 *expected, const Uint8 *actual, Uint8 *diff)
{
    CR_Format format = CR_DescribeFormat(info->format);
    int bytes = format.bytesPerChannel;
    int pixels = (int) (info->width * info->height);
    Errors errors = {0};
    for (int p = 0; p < pixels; p++) {
        double maximum = 0;
        int over = 0;
        for (int channel = 0; channel < format.channels; channel++) {
            int index = p * format.channels + channel;
            double a = sample(expected, index, bytes);
            double b = sample(actual, index, bytes);
            int invalid = !isfinite(a) || !isfinite(b);
            double delta = invalid ? INFINITY : fabs(a - b);
            double threshold = bytes == 1 ? run->tolerance : run->atol + run->rtol * fabs(a);
            if (invalid || delta > threshold) {
                if (!errors.over && !over) {
                    errors.x = p % info->width;
                    errors.y = p / info->width;
                    errors.channel = channel;
                    errors.expected = a;
                    errors.actual = b;
                }
                over = 1;
            }
            errors.nonfinite += invalid;
            errors.sum += delta;
            maximum = SDL_max(maximum, delta);
        }
        errors.peak = SDL_max(errors.peak, maximum);
        if (maximum) errors.changed++;
        errors.over += over;
        if (diff) {
            double scaled = maximum * (bytes == 1 ? 8 : 8 * 255);
            Uint8 intensity = (Uint8) ceil(SDL_min(scaled, 255.0));
            Uint8 *out = diff + 4u * (size_t) p;
            out[0] = over ? SDL_max(intensity, 48) : intensity;
            out[1] = out[2] = over ? 0 : intensity;
            out[3] = 255;
        }
    }
    return errors;
}

/* The preview is opaque so a texture's RGB remains visible even at alpha zero.
 * Values outside [0, 1] and alpha are preserved in the accompanying raw file. */
static int preview(const CR_Replay *run, const CR_Attachment *info, const char *kind, const Uint8 *pixels)
{
    CR_Format format = CR_DescribeFormat(info->format);
    size_t count = (size_t) info->width * info->height;
    Uint8 *rgba = SDL_malloc(count * 4);
    if (!rgba) {
        SDL_OutOfMemory();
        return 0;
    }
    for (size_t i = 0; i < count; i++) {
        Uint8 *out = rgba + i * 4;
        out[2] = 0;
        out[3] = 255;
        for (int c = 0; c < SDL_min(3, format.channels); c++) {
            int index = (int) i * format.channels + c;
            double value = sample(pixels, index, format.bytesPerChannel);
            if (format.bytesPerChannel != 1) value *= 255;
            int dst = info->format == FNA3D_SURFACEFORMAT_COLORBGRA_EXT ? 2 - c : c;
            out[dst] = isfinite(value) ? (Uint8) SDL_clamp(value + 0.5, 0, 255) : 0;
        }
        if (format.channels == 1) out[1] = out[2] = out[0];
    }
    char prefix[64];
    SDL_snprintf(prefix, sizeof(prefix), "%s-p%04u-s%u", kind, info->pass, info->slot);
    int ok = CR_SaveFrame(run->output, prefix, info->present, info->width, info->height, rgba);
    SDL_free(rgba);
    return ok;
}

static int dump(const CR_Replay *run, const CR_Attachment *info, const char *kind,
    const Uint8 *pixels, int length)
{
    char name[96];
    SDL_snprintf(name, sizeof(name), "%s-p%04u-s%u-%08u.bin", kind, info->pass, info->slot, info->present);
    SDL_RWops *file = CR_Open(run->output, name, "wb");
    if (!file) return 0;
    int ok = SDL_RWwrite(file, pixels, 1, length) == (size_t) length;
    return SDL_RWclose(file) == 0 && ok && preview(run, info, kind, pixels);
}

static int report(const CR_Replay *run, const CR_Attachment *info, Uint64 offset, int length,
    const Uint8 *expected, const Uint8 *actual, const Errors *errors)
{
    double mae = errors->sum / (length / CR_DescribeFormat(info->format).bytesPerChannel);
    char first[112] = ",,,,";
    if (errors->over) {
        snprintf(first, sizeof(first), "%d,%d,%d,%.9g,%.9g",
            errors->x, errors->y, errors->channel, errors->expected, errors->actual);
    }
    char row[240];
    int n = snprintf(row, sizeof(row), ",%.12g,%.12g,%u,%u,%u,%s\n",
        mae, errors->peak, errors->changed, errors->over, errors->nonfinite, first);
    if (!CR_WriteIdentity(run->passReport, run->first, info, offset, length) ||
        n <= 0 || (size_t) n >= sizeof(row) || SDL_RWwrite(run->passReport, row, 1, n) != (size_t) n) return 0;
    if ((run->dumpAll || errors->over) && !dump(run, info, "actual", actual, length)) return 0;
    if (!errors->over) return 1;

    if (!dump(run, info, "expected", expected, length)) return 0;
    Uint8 *diff = SDL_malloc((size_t) info->width * info->height * 4);
    if (!diff) {
        SDL_OutOfMemory();
        return 0;
    }
    compare(run, info, expected, actual, diff);
    char kind[48];
    SDL_snprintf(kind, sizeof(kind), "diff-p%04u-s%u", info->pass, info->slot);
    int ok = CR_SaveFrame(run->output, kind, info->present, info->width, info->height, diff);
    SDL_free(diff);
    return ok;
}

static int selected(const CR_Replay *run, const CR_Attachment *info)
{
    if (run->single && info->present - run->first != run->frame) return 0;
    if (!run->passFilter) return 1;
    Uint32 ordinal;
    if (CR_ParseUint(run->passFilter, &ordinal)) return info->pass == ordinal;
    return SDL_strcmp(run->passFilter, info->name) == 0;
}

int CR_CheckAttachment(void *user, FNA3D_Device *device, FNA3D_Texture *texture,
    const CR_Attachment *info, int length)
{
    CR_Replay *run = user;
    CR_Attachment reference;
    if (run->seen >= run->attachments || SDL_RWread(run->references, &reference, sizeof(reference), 1) != 1 ||
        SDL_memcmp(&reference, info, sizeof(reference)) != 0) {
        SDL_SetError("Attachment %u does not match the replayed command, binding or pass metadata", run->seen);
        return 0;
    }
    run->seen++;
    if (run->computeDown4 && (!run->single || info->present - run->first == run->frame) &&
        !SDL_strcmp(info->name, "Down4")) run->down4Outputs++;
    Sint64 offset = SDL_RWtell(run->references);
    if (offset < 0) return 0;

    /* Preserve the capture's GPU readback schedule even for a filtered comparison. */
    Uint8 *actual = CR_ReadAttachment(device, texture, info, length);
    if (!actual) return 0;
    if (!selected(run, info)) {
        SDL_free(actual);
        return SDL_RWseek(run->references, length, RW_SEEK_CUR) == offset + length;
    }
    Uint8 *expected = SDL_malloc(length);
    if (!expected || SDL_RWread(run->references, expected, 1, length) != (size_t) length) {
        SDL_free(expected);
        SDL_free(actual);
        SDL_SetError("Cannot read attachment data");
        return 0;
    }
    CR_Format format = CR_DescribeFormat(info->format);
    Errors errors = {0};
    if (format.bytesPerChannel != 1 || SDL_memcmp(expected, actual, length)) {
        errors = compare(run, info, expected, actual, NULL);
    }
    int ok = !run->passReport || report(run, info, offset, length, expected, actual, &errors);
    SDL_free(expected);
    SDL_free(actual);
    if (!ok) return 0;
    if (errors.over && !run->passFailed) {
        fprintf(stderr, "First pass mismatch: frame %u (present %u), pass %u (%s), slot %u, "
            "target %u %s, pixel (%d,%d) channel %d: expected %.9g got %.9g; %u pixels over, peak %.9g\n",
            info->present - run->first, info->present, info->pass, info->name, info->slot, info->target,
            format.name, errors.x, errors.y, errors.channel, errors.expected, errors.actual,
            errors.over, errors.peak);
    }
    if (errors.over) run->passFailed++;
    double *peak = format.bytesPerChannel == 1 ? &run->maxByteError : &run->maxFloatError;
    *peak = SDL_max(*peak, errors.peak);
    run->passChecked++;
    return 1;
}

int CR_PassesComplete(CR_Replay *run)
{
    if (!run->passes) return 1;
    if (!run->passChecked) {
        fprintf(stderr, "No pass outputs matched the requested selection\n");
        return 0;
    }
    if (run->single && run->frame + 1 < run->count && run->seen < run->attachments) {
        /* A single-frame replay may stop early, but must not leave an output
         * for the requested frame unconsumed. */
        CR_Attachment next;
        return SDL_RWread(run->references, &next, sizeof(next), 1) == 1 &&
            next.present > run->first + run->frame;
    }
    return run->seen == run->attachments && SDL_RWtell(run->references) == SDL_RWsize(run->references);
}

# Called by replay.cmake with a fresh work directory, fixture, player and run().
set(trace "${work}/passes.crtrace")
set(ENV{CELESTERENDER_CAPTURE} "${trace}")
set(ENV{CELESTERENDER_PASSES} "1")
set(ENV{CELESTERENDER_START} "trigger")
set(ENV{CELESTERENDER_FRAMES} "3")
run(0 "${fixture}" trigger)
run(0 "${player}" "${trace}" --out pass-ok --dump-all)
set(extra_drivers "$ENV{CELESTERENDER_TEST_DRIVERS}")
foreach(driver IN LISTS extra_drivers)
    run(0 "${player}" "${trace}" --driver "${driver}")
endforeach()
run(0 "${player}" "${trace}" --frame 1 --pass Height)
run(2 "${player}" "${trace}" --frame 0 --pass Height)
run(2 "${player}" "${trace}" --pass 99)
run(2 "${player}" "${trace}" --frames-only --pass 0)
run(2 "${player}" "${trace}" --float-atol nan)
run(2 "${player}" "${trace}" --float-rtol -1)

file(READ "${trace}/manifest.txt" baseline)
file(READ "${trace}/passes.csv" index)
if(NOT baseline MATCHES "CelesteRender 2\nfirst 1\nframes 3" OR NOT baseline MATCHES "attachments 10\n"
    OR index MATCHES "Warmup" OR NOT index MATCHES "0,1,0,1,2,Layers,8,4,RGBA8,0,1,marker"
    OR NOT index MATCHES "0,1,1,0,1,Reuse,8,4,RGBA8,0,1,bind"
    OR NOT index MATCHES "1,2,0,0,4,Height,8,4,R32F"
    OR NOT index MATCHES "2,3,0,0,0,Clear,96,72,RGBA8")
    message(FATAL_ERROR "Wrong trigger, marker, MRT or lifetime tracking:\n${index}")
endif()

# Verify known GPU values independently of the comparison code. In particular
# the first clear must not be deferred until after a marker or lose hidden RGB.
function(check_sample label expected)
    if(NOT index MATCHES ",${label},[0-9]+,[0-9]+,[^,]+,[0-9]+,[0-9]+,[a-z]+,[0-9]+,([0-9]+),")
        message(FATAL_ERROR "No index entry for ${label}")
    endif()
    set(offset "${CMAKE_MATCH_1}")
    string(LENGTH "${expected}" digits)
    math(EXPR length "${digits} / 2")
    file(READ "${trace}/passes.bin" actual OFFSET ${offset} LIMIT ${length} HEX)
    if(NOT "${actual}" STREQUAL "${expected}")
        message(FATAL_ERROR "${label}: expected ${expected}, got ${actual}")
    endif()
endfunction()
check_sample(Layers ff000000)
check_sample(Reuse 00ff00ff)
check_sample(Fluence 004000b80030003c)
check_sample(Height 000040c0)
check_sample(Narrow 002c)

# Diagnostic reads must not recursively become new FNA commands.
set(ENV{CELESTERENDER_START} "1")
set(ENV{CELESTERENDER_PASSES} "0")
set(ENV{CELESTERENDER_CAPTURE} "${work}/no-passes.crtrace")
run(0 "${fixture}" normal)
file(SHA256 "${trace}/commands.bin" instrumented)
file(SHA256 "${work}/no-passes.crtrace/commands.bin" ordinary)
if(NOT instrumented STREQUAL ordinary)
    message(FATAL_ERROR "Pass capture changed the graphics command stream")
endif()
set(ENV{CELESTERENDER_PASSES} "1")

# Correct data with inconsistent manifest coverage is still an error.
string(REPLACE "attachments 10\n" "attachments 11\n" incomplete "${baseline}")
file(WRITE "${trace}/manifest.txt" "${incomplete}")
run(2 "${player}" "${trace}")

# Change ONLY the underlying commands. The matching checksum and command
# layout distinguish a genuine rendering regression from a damaged recording.
set(variant "${work}/changed.crtrace")
set(ENV{CELESTERENDER_CAPTURE} "${variant}")
run(0 "${fixture}" changed)
file(READ "${variant}/manifest.txt" altered)
string(REGEX MATCH "\ncrc32 [a-f0-9]+" new_crc "${altered}")
string(REGEX REPLACE "\ncrc32 [a-f0-9]+" "${new_crc}" mixed "${baseline}")
file(COPY_FILE "${variant}/commands.bin" "${trace}/commands.bin")
file(WRITE "${trace}/manifest.txt" "${mixed}")
run(0 "${player}" "${trace}" --frames-only)
run(1 "${player}" "${trace}" --out pass-fail)
file(READ "${work}/pass-fail/passes.csv" mismatches)
if(NOT mismatches MATCHES "Layers,8,4,RGBA8,[^\n]+,0.25,1,32,32,0,0,0,3,0,1"
    OR NOT mismatches MATCHES "Fluence,8,4,RGBA16F,[^\n]+,0.0625,0.25,32,32,0,0,0,0,2,2.25"
    OR NOT EXISTS "${work}/pass-fail/diff-p0000-s1-00000001.png"
    OR NOT EXISTS "${work}/pass-fail/actual-p0002-s0-00000001.png"
    OR NOT EXISTS "${work}/pass-fail/actual-p0002-s0-00000001.bin"
    OR NOT EXISTS "${work}/pass-fail/expected-p0002-s0-00000001.bin")
    message(FATAL_ERROR "Hidden alpha or HDR regression was not localized:\n${mismatches}")
endif()
run(1 "${player}" "${trace}" --frame 0 --pass Layers)
run(0 "${player}" "${trace}" --frame 0 --pass 1)
run(1 "${player}" "${trace}" --pass 2 --float-atol 0.24)
run(0 "${player}" "${trace}" --pass Fluence --float-rtol 0.125)
run(1 "${player}" "${trace}" --tolerance 1)
run(0 "${player}" "${trace}" --tolerance 1 --float-atol 0.25)
run(0 "${player}" "${trace}" --frame 2)

# Equal-length replacement with the wrong CRC, truncation and missing sidecar.
file(COPY_FILE "${variant}/passes.bin" "${trace}/passes.bin")
run(2 "${player}" "${trace}" --frame 0)
file(WRITE "${trace}/passes.bin" "short")
run(2 "${player}" "${trace}")
file(REMOVE "${trace}/passes.bin")
run(2 "${player}" "${trace}")

# Even two identical infinities must fail; no tolerance makes them valid.
set(ENV{CELESTERENDER_CAPTURE} "${work}/invalid.crtrace")
run(0 "${fixture}" invalid)
run(1 "${player}" "${work}/invalid.crtrace" --pass Height --float-atol 1e30 --out nonfinite)
file(READ "${work}/nonfinite/passes.csv" invalid)
if(NOT invalid MATCHES "Height,[^\n]+,32,32,32,0,0,0,")
    message(FATAL_ERROR "Non-finite channel was ignored:\n${invalid}")
endif()

set(ENV{CELESTERENDER_CAPTURE} "${work}/oversize.crtrace")
set(ENV{CELESTERENDER_MAX_MB} "1")
run(0 "${fixture}" oversize)
if(EXISTS "${work}/oversize.crtrace/manifest.txt")
    message(FATAL_ERROR "A truncated pass capture must not be sealed")
endif()
run(2 "${player}" "${work}/oversize.crtrace")

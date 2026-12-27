cmake_minimum_required(VERSION 3.22)
project(CelesteRender LANGUAGES C)

option(CELESTERENDER_REPLAY "Build the opt-in render capture DLL and replay verifier" OFF)
option(CELESTERENDER_COMPUTE "Enable the Vulkan compute extension (also included in replay builds)" OFF)

if(CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_CURRENT_BINARY_DIR)
    message(FATAL_ERROR "Use an out-of-source build: cmake -S . -B build")
endif()

set(fna "${CMAKE_CURRENT_SOURCE_DIR}/external/FNA3D")
foreach(input IN ITEMS src/FNA3D_Driver_Vulkan.c MojoShader/mojoshader.c Vulkan-Headers/include/vulkan/vulkan.h)
    if(NOT EXISTS "${fna}/${input}")
        message(FATAL_ERROR "Missing ${input}. Run: git submodule update --init --recursive")
    endif()
endforeach()

set(CMAKE_POLICY_VERSION_MINIMUM 3.16)
find_package(Git REQUIRED)
find_package(SDL2 2.26 CONFIG QUIET)
if(NOT SDL2_FOUND)
    if(MSVC AND CMAKE_C_COMPILER_ARCHITECTURE_ID MATCHES "^(X86|x64)$")
        # The game ships the SDL runtime, not the development headers and import library.
        set(sdk "${CMAKE_CURRENT_BINARY_DIR}/sdk")
        file(DOWNLOAD
            "https://github.com/libsdl-org/SDL/releases/download/release-2.28.5/SDL2-devel-2.28.5-VC.zip"
            "${sdk}/SDL2-VC.zip" TLS_VERIFY ON TIMEOUT 120
            EXPECTED_HASH SHA256=4ac4ba2208410b7b984759ee12e13e0606bd62032b5ddc36fb7d96b9ade78871)
        file(ARCHIVE_EXTRACT INPUT "${sdk}/SDL2-VC.zip" DESTINATION "${sdk}")
        set(SDL2_ROOT "${sdk}/SDL2-2.28.5")
    endif()
    find_package(SDL2 2.26 CONFIG REQUIRED)
endif()

# Build the Everest 6662 baseline without patching a developer's checkout.
set(stage "${CMAKE_CURRENT_BINARY_DIR}/everest-6662/FNA3D")
file(GLOB_RECURSE inputs CONFIGURE_DEPENDS RELATIVE "${fna}"
    "${fna}/src/*" "${fna}/include/*" "${fna}/replay/*"
    "${fna}/MojoShader/*.c" "${fna}/MojoShader/*.h"
    "${fna}/Vulkan-Headers/include/*")
foreach(input IN ITEMS CMakeLists.txt MojoShader/CMakeLists.txt ${inputs})
    configure_file("${fna}/${input}" "${stage}/${input}" COPYONLY)
endforeach()
# These files are created, not modified, by the headless patches.
file(REMOVE "${stage}/src/FNA3D_Driver_Headless.c" "${stage}/MojoShader/mojoshader_headless.c")

function(apply_source_patch dir patch)
    # Inside a checkout, git apply would silently skip paths outside the
    # current subdirectory. Treat each staged tree as a standalone directory.
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -E env "GIT_CEILING_DIRECTORIES=${CMAKE_CURRENT_BINARY_DIR}"
            "${GIT_EXECUTABLE}" apply --no-index --ignore-space-change --whitespace=nowarn "${patch}"
        WORKING_DIRECTORY "${dir}"
        COMMAND_ERROR_IS_FATAL ANY)
endfunction()

set(everest_libs "3311fc976af2c8e630eb14d250dcedc516b93df8")
function(apply_everest_patch dir name sha256)
    set(patch "${CMAKE_CURRENT_BINARY_DIR}/patches/${name}.patch")
    file(DOWNLOAD
        "https://raw.githubusercontent.com/EverestAPI/Everest-libs/${everest_libs}/patches/${name}.patch"
        "${patch}" EXPECTED_HASH "SHA256=${sha256}" TLS_VERIFY ON TIMEOUT 60)
    apply_source_patch("${dir}" "${patch}")
endfunction()

apply_everest_patch("${stage}" FNA3D_ExclusiveFullscreen
    51e0380b0a9c5028fc77062944ca019b1db21391294b68535b571aeee0eed340)
apply_everest_patch("${stage}" FNA3D_Headless
    39aacb95ba3e83215eb82a00a9294e60ef0e31102ceadf6ca8458f0b535bd423)
apply_everest_patch("${stage}/MojoShader" MojoShader_Headless
    665d48f2579aad5ef69c29f09a1e6b5fe281d9406fc7c53be2db9785c7fce5e0)
if(NOT EXISTS "${stage}/src/FNA3D_Driver_Headless.c" OR NOT EXISTS "${stage}/MojoShader/mojoshader_headless.c")
    message(FATAL_ERROR "Git skipped the Everest patches; refusing to build a stock driver by mistake.")
endif()

# The pinned upstream project predates the MSVC runtime selection policy.
set(CMAKE_POLICY_DEFAULT_CMP0091 NEW)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
if(CELESTERENDER_COMPUTE OR CELESTERENDER_REPLAY)
    set(compute_patch "${CMAKE_CURRENT_SOURCE_DIR}/patches/vulkan-compute.patch")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${compute_patch}")
    apply_source_patch("${stage}" "${compute_patch}")
endif()
if(CELESTERENDER_REPLAY)
    if(TRACING_SUPPORT)
        message(FATAL_ERROR "Use CELESTERENDER_REPLAY without upstream TRACING_SUPPORT.")
    endif()
    set(replay_patch "${CMAKE_CURRENT_SOURCE_DIR}/patches/render-replay.patch")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${replay_patch}")
    apply_source_patch("${stage}" "${replay_patch}")
endif()
add_subdirectory("${stage}" fna3d)

if(CELESTERENDER_COMPUTE OR CELESTERENDER_REPLAY)
    target_include_directories(FNA3D
        PUBLIC "$<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>"
        PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/compute")

    # Keep the examples self-contained. Use a local compiler when available,
    # otherwise embed the validated modules shipped with these exact sources.
    find_program(CR_GLSLANG NAMES glslangValidator glslang HINTS "$ENV{VULKAN_SDK}/Bin")
    function(cr_shader name source sha)
        set(source "${CMAKE_CURRENT_SOURCE_DIR}/${source}")
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}" "${source}.spv")
        if(CR_GLSLANG)
            set(binary "${CMAKE_CURRENT_BINARY_DIR}/${name}.spv")
            execute_process(COMMAND "${CR_GLSLANG}" -V --target-env vulkan1.0 -Os "${source}" -o "${binary}"
                COMMAND_ERROR_IS_FATAL ANY)
        else()
            file(SHA256 "${source}" hash)
            if(NOT hash STREQUAL sha)
                message(FATAL_ERROR "Edited ${source} needs glslangValidator. Set CR_GLSLANG to its path.")
            endif()
            set(binary "${source}.spv")
        endif()
        file(READ "${binary}" hex HEX)
        string(REGEX REPLACE "(..)(..)(..)(..)" "0x\\4\\3\\2\\1u,\n" words "${hex}")
        file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/shaders/${name}.h"
            CONTENT "static const uint32_t ${name}[] = {\n${words}};\n")
    endfunction()
    cr_shader(down4_spv shaders/down4.comp 2631922c2b13e06de1e045641db016f25f0136c2b151821c31de7a676dc5b621)

    add_library(celesterender-down4 SHARED EXCLUDE_FROM_ALL examples/adapter.c examples/down4.c)
    target_include_directories(celesterender-down4 PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/shaders")
    target_link_libraries(celesterender-down4 PRIVATE FNA3D)
    set_target_properties(celesterender-down4 PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/fna3d")
endif()

if(CELESTERENDER_REPLAY)
    target_sources(FNA3D PRIVATE replay/capture.c replay/frames.c replay/passes.c)
    target_include_directories(FNA3D PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/replay")
    target_compile_definitions(FNA3D PRIVATE FNA3D_TRACING CR_CAPTURE_LIBRARY)

    add_executable(celesterender-replay replay/main.c replay/frames.c replay/passes.c
        replay/verify.c replay/replace.c replay/gpu.c examples/down4.c "${stage}/replay/replay.c")
    get_directory_property(fna_defines DIRECTORY "${stage}" COMPILE_DEFINITIONS)
    target_compile_definitions(celesterender-replay PRIVATE SDL_MAIN_HANDLED ${fna_defines})
    target_include_directories(celesterender-replay PRIVATE replay examples "${stage}/MojoShader" "${CMAKE_CURRENT_BINARY_DIR}/shaders")
    target_link_libraries(celesterender-replay PRIVATE FNA3D SDL2::SDL2)
    if(UNIX)
        target_link_libraries(celesterender-replay PRIVATE m)
    endif()
    set_target_properties(celesterender-replay PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/fna3d")
    if(WIN32)
        add_custom_command(TARGET celesterender-replay POST_BUILD
            COMMAND "${CMAKE_COMMAND}" -E copy_if_different "$<TARGET_FILE:SDL2::SDL2>"
                "$<TARGET_FILE_DIR:celesterender-replay>")
    endif()

    include(CTest)
    if(BUILD_TESTING)
        cr_shader(affine_spv tests/affine.comp bf7911a71188fe2d0141be9bac97a20e6bcdf400d420dc8b3d5283b5dcb5daaf)
        add_executable(compute-fixture tests/compute_fixture.c examples/down4.c)
        target_compile_definitions(compute-fixture PRIVATE SDL_MAIN_HANDLED)
        target_include_directories(compute-fixture PRIVATE examples "${CMAKE_CURRENT_BINARY_DIR}/shaders")
        target_link_libraries(compute-fixture PRIVATE FNA3D SDL2::SDL2)
        if(UNIX)
            target_link_libraries(compute-fixture PRIVATE m)
        endif()
        set_target_properties(compute-fixture PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/fna3d")
        add_test(NAME vulkan_compute COMMAND compute-fixture)
        set_tests_properties(vulkan_compute PROPERTIES RESOURCE_LOCK celesterender_gpu
            ENVIRONMENT "FNA3D_VULKAN_PIPELINE_CACHE_FILE_NAME=${CMAKE_CURRENT_BINARY_DIR}/Testing/compute-cache.bin")
        add_executable(render-fixture tests/trace_fixture.c)
        target_compile_definitions(render-fixture PRIVATE SDL_MAIN_HANDLED)
        target_link_libraries(render-fixture PRIVATE FNA3D SDL2::SDL2)
        set_target_properties(render-fixture PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/fna3d")
        add_test(NAME render_replay COMMAND "${CMAKE_COMMAND}"
            "-Dplayer=$<TARGET_FILE:celesterender-replay>" "-Dfixture=$<TARGET_FILE:render-fixture>"
            "-Dcompute=$<TARGET_FILE:compute-fixture>"
            "-Dwork=${CMAKE_CURRENT_BINARY_DIR}/Testing" -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/replay.cmake")
        set_tests_properties(render_replay PROPERTIES RESOURCE_LOCK celesterender_gpu)
        set(CELESTERENDER_TEST_TRACES "" CACHE PATH "Directory of trusted local *.crtrace fixtures")
        if(CELESTERENDER_TEST_TRACES)
            file(GLOB fixtures CONFIGURE_DEPENDS "${CELESTERENDER_TEST_TRACES}/*.crtrace")
            if(NOT fixtures)
                message(FATAL_ERROR "No *.crtrace fixtures in ${CELESTERENDER_TEST_TRACES}")
            endif()
            foreach(trace IN LISTS fixtures)
                get_filename_component(name "${trace}" NAME)
                add_test(NAME "replay.${name}" COMMAND celesterender-replay "${trace}")
                set(replays "replay.${name}")
                if(EXISTS "${trace}/passes.csv" AND EXISTS "${trace}/manifest.txt")
                    file(STRINGS "${trace}/manifest.txt" version LIMIT_COUNT 1)
                    file(STRINGS "${trace}/passes.csv" down4 LIMIT_COUNT 1 REGEX ",Down4,[0-9]+,[0-9]+,RGBA16F,1,0,bind,")
                    if(version STREQUAL "CelesteRender 2" AND down4)
                        add_test(NAME "direct.${name}" COMMAND celesterender-replay "${trace}" --compute-down4)
                        add_test(NAME "copy.${name}" COMMAND celesterender-replay "${trace}" --compute-down4-copy)
                        add_test(NAME "control.${name}" COMMAND celesterender-replay "${trace}" --compute-down4 --frames-only)
                        list(APPEND replays "direct.${name}" "copy.${name}" "control.${name}")
                    endif()
                endif()
                set_tests_properties(${replays} PROPERTIES
                    RESOURCE_LOCK celesterender_gpu
                    ENVIRONMENT "FNA3D_VULKAN_PIPELINE_CACHE_FILE_NAME=${CMAKE_CURRENT_BINARY_DIR}/Testing/vk-cache.bin")
            endforeach()
        endif()
    endif()
endif()

cmake_minimum_required(VERSION 3.22)
project(CelesteRender LANGUAGES C)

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

set(everest_libs "3311fc976af2c8e630eb14d250dcedc516b93df8")
function(apply_everest_patch dir name sha256)
    set(patch "${CMAKE_CURRENT_BINARY_DIR}/patches/${name}.patch")
    file(DOWNLOAD
        "https://raw.githubusercontent.com/EverestAPI/Everest-libs/${everest_libs}/patches/${name}.patch"
        "${patch}" EXPECTED_HASH "SHA256=${sha256}" TLS_VERIFY ON TIMEOUT 60)
    # Inside a checkout, git apply would silently skip paths outside the
    # current subdirectory. Treat each staged tree as a standalone directory.
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -E env "GIT_CEILING_DIRECTORIES=${CMAKE_CURRENT_BINARY_DIR}"
            "${GIT_EXECUTABLE}" apply --no-index --ignore-space-change --whitespace=nowarn "${patch}"
        WORKING_DIRECTORY "${dir}"
        COMMAND_ERROR_IS_FATAL ANY)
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
add_subdirectory("${stage}" fna3d)

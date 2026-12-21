cmake_minimum_required(VERSION 3.22)

#
# This file is generated only once,
# and is not re-generated if converter is called multiple times.
#
# User is free to modify the file as much as necessary
#

# Setup compiler settings
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)


# Define the build type
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE "Debug")
endif()

# Set the project name
set(CMAKE_PROJECT_NAME glasses-detector-firmware)

# Enable compile command to ease indexing with e.g. clangd
set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

# Core project settings
project(${CMAKE_PROJECT_NAME})
message("Build type: " ${CMAKE_BUILD_TYPE})

# Enable CMake support for ASM and C languages
enable_language(C ASM)

# Create an executable object type
add_executable(${CMAKE_PROJECT_NAME})

# Add STM32CubeMX generated sources
add_subdirectory(cmake/stm32cubemx)

# Alternative generated network, e.g. -DNET_APP_DIR=X-CUBE-AI/App-time (code
# generated with stedgeai --optimization time). Swaps the network sources and
# include directory that cmake/stm32cubemx points at X-CUBE-AI/App, without
# editing that CubeMX-owned file. Empty keeps X-CUBE-AI/App.
if(NET_APP_DIR)
    set(_net_alt ${CMAKE_SOURCE_DIR}/${NET_APP_DIR})
    get_target_property(_net_srcs ${CMAKE_PROJECT_NAME} SOURCES)
    list(TRANSFORM _net_srcs REPLACE "^.*/X-CUBE-AI/App/" "${_net_alt}/")
    set_property(TARGET ${CMAKE_PROJECT_NAME} PROPERTY SOURCES ${_net_srcs})
    get_target_property(_net_incs stm32cubemx INTERFACE_INCLUDE_DIRECTORIES)
    list(TRANSFORM _net_incs REPLACE "^.*/X-CUBE-AI/App$" "${_net_alt}")
    set_property(TARGET stm32cubemx PROPERTY INTERFACE_INCLUDE_DIRECTORIES ${_net_incs})
    message(STATUS "Network code from ${NET_APP_DIR}")
endif()

# CPU_CACHES=0 must reach the compiler too, and $<BOOL:0> is false
if(DEFINED CPU_CACHES)
    set(CPU_CACHES_SET 1)
endif()

# Link directories setup
target_link_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined library search paths
)

# Add sources to executable
target_sources(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user sources here
    Core/Src/ov2640.c
    Core/Src/preprocess.c
    Core/Src/usb_stream.c
)

# Add include paths
target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined include paths
)

# Add project symbols (macros)
target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined symbols
    # Application mode override (see APP_MODE in Core/Src/main.c); empty keeps the default
    $<$<BOOL:${APP_MODE}>:APP_MODE=${APP_MODE}>
    # Network input inside the activations, and the two-path self-test (see main.c)
    $<$<BOOL:${NET_INPUT_IN_ACTS}>:NET_INPUT_IN_ACTS=${NET_INPUT_IN_ACTS}>
    $<$<BOOL:${NET_INPUT_SELFTEST}>:NET_INPUT_SELFTEST=${NET_INPUT_SELFTEST}>
    # CPU caches kept on (bit 0 I, bit 1 D; see main.c). Defined whenever given,
    # since 0 (both off) is a valid value
    $<$<BOOL:${CPU_CACHES_SET}>:CPU_CACHES=${CPU_CACHES}>
    # MODE_POWER: alternate the reference configuration and the low-power one (see main.c)
    $<$<BOOL:${POWER_AB}>:POWER_AB=${POWER_AB}>
)

# Remove wrong libob.a library dependency when using cpp files
list(REMOVE_ITEM CMAKE_C_IMPLICIT_LINK_LIBRARIES ob)

# Add linked libraries
target_link_libraries(${CMAKE_PROJECT_NAME}
    stm32cubemx

    # Add user defined libraries
)

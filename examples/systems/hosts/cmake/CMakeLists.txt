cmake_minimum_required(VERSION 3.16)
project(AetherSystemsHost LANGUAGES C CXX)

if(NOT AETHER_SYSTEMS_SDK)
  get_filename_component(AETHER_SYSTEMS_SDK "${CMAKE_CURRENT_SOURCE_DIR}/../../.." REALPATH)
endif()
set(import "${AETHER_SYSTEMS_SDK}/cmake/AetherSystems.cmake")

set(AETHER_SYSTEMS_COMPONENTS ir)
include("${import}")
add_executable(ir_host ir.c)
target_link_libraries(ir_host PRIVATE AetherSystems::ir)
if(IR_ONLY)
  return()
endif()

# Optional existing Graphics SDK archive supplies pool and command symbols.
# This example only touches the CPU part of that archive.
if(AETHER_GRAPHICS_ARCHIVE)
  add_library(ExistingGraphics STATIC IMPORTED)
  set_target_properties(ExistingGraphics PROPERTIES IMPORTED_LOCATION "${AETHER_GRAPHICS_ARCHIVE}")
  set(AETHER_SYSTEMS_GRAPHICS_TARGET ExistingGraphics)
endif()

set(AETHER_SYSTEMS_COMPONENTS queue devices protocol_io endpoint blocks profile dx vector)
include("${import}")
add_executable(systems_host host.cpp)
target_compile_features(systems_host PRIVATE cxx_std_17)
target_link_libraries(systems_host PRIVATE
  AetherSystems::queue AetherSystems::devices AetherSystems::endpoint
  AetherSystems::protocol_io AetherSystems::blocks AetherSystems::profile
  AetherSystems::dx AetherSystems::vector)

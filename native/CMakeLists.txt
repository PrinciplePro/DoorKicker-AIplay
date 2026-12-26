cmake_minimum_required(VERSION 3.20)
project(dk2_ai_bridge VERSION 0.1.0 LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Static CRT per dk2ml rules (no VC++ redistributable needed; matches Release ABI)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

if(NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
    message(FATAL_ERROR "Door Kickers 2 is 64-bit; configure with an x64 toolchain")
endif()

set(DK2ML_INCLUDE "${CMAKE_CURRENT_SOURCE_DIR}/dk2ml" CACHE PATH "Folder containing official dk2ml.h and dk2ml.hpp")
if(NOT EXISTS "${DK2ML_INCLUDE}/dk2ml.hpp")
    message(FATAL_ERROR "dk2ml.h/dk2ml.hpp not found in ${DK2ML_INCLUDE}")
endif()

add_library(${PROJECT_NAME} SHARED
    src/plugin.cpp
    src/game_bindings.cpp
    src/game_state.cpp
    src/http_server.cpp
)

target_include_directories(${PROJECT_NAME} PRIVATE
    "${DK2ML_INCLUDE}"
    "${CMAKE_CURRENT_SOURCE_DIR}/src"
)

target_compile_definitions(${PROJECT_NAME} PRIVATE
    UNICODE
    _UNICODE
    WIN32_LEAN_AND_MEAN
    NOMINMAX
    _CRT_SECURE_NO_WARNINGS
)

if(MSVC)
    target_compile_options(${PROJECT_NAME} PRIVATE /W4 /permissive- /utf-8)
endif()

target_link_libraries(${PROJECT_NAME} PRIVATE ws2_32 user32)

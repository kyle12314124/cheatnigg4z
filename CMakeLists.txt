cmake_minimum_required(VERSION 3.20)
project(plate LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# vendored imgui (git clone --depth 1 --branch v1.91.5 https://github.com/ocornut/imgui third_party/imgui)
set(IMGUI_DIR "${CMAKE_CURRENT_SOURCE_DIR}/third_party/imgui")

add_library(imgui STATIC
    ${IMGUI_DIR}/imgui.cpp
    ${IMGUI_DIR}/imgui_draw.cpp
    ${IMGUI_DIR}/imgui_tables.cpp
    ${IMGUI_DIR}/imgui_widgets.cpp
    ${IMGUI_DIR}/backends/imgui_impl_dx11.cpp
    ${IMGUI_DIR}/backends/imgui_impl_win32.cpp)
target_include_directories(imgui PUBLIC ${IMGUI_DIR} ${IMGUI_DIR}/backends)

add_executable(plate WIN32 src/main.cpp)
target_link_libraries(plate PRIVATE imgui d3d11 dxgi dwmapi psapi user32 shell32 ole32 winmm)
target_compile_options(plate PRIVATE /W4 /permissive-)
target_compile_definitions(plate PRIVATE UNICODE _UNICODE NOMINMAX WIN32_LEAN_AND_MEAN)

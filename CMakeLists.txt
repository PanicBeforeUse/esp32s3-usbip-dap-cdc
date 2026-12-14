cmake_minimum_required(VERSION 3.5)

# Stop before ESP-IDF configuration if the builder has not provided USB IDs.
# Reset both inputs so a missing line cannot inherit a value from CMake's cache.
set(PROBE_USB_VID "")
set(PROBE_USB_PID "")
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/usb_ids.local.cmake")
    message(FATAL_ERROR "Copy usb_ids.example.cmake to usb_ids.local.cmake and fill in your authorized USB VID and PID.")
endif()
include("${CMAKE_CURRENT_SOURCE_DIR}/usb_ids.local.cmake")
foreach(field IN ITEMS PROBE_USB_VID PROBE_USB_PID)
    if(NOT "${${field}}" MATCHES "^0[xX][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]$")
        message(FATAL_ERROR "Set ${field} in usb_ids.local.cmake to 0x followed by four hex digits. No default is provided.")
    endif()
endforeach()
if(PROBE_USB_VID MATCHES "^0[xX]0000$")
    message(FATAL_ERROR "PROBE_USB_VID cannot be zero. Set an authorized vendor ID in usb_ids.local.cmake.")
endif()
configure_file(components/USBIP/probe_usb_ids.h.in
               "${CMAKE_CURRENT_BINARY_DIR}/probe-config/probe_usb_ids.h" @ONLY)
include_directories("${CMAKE_CURRENT_BINARY_DIR}/probe-config")

# Colored  Compiler Output with ninja
add_compile_options (-fdiagnostics-color=always)

include_directories(${CMAKE_CURRENT_SOURCE_DIR})

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(wireless_esp_dap)

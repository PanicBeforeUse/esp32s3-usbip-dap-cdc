cmake_minimum_required(VERSION 3.5)

# Only the local file supplies IDs. A missing line must never reuse a cached ID.
foreach(field IN ITEMS PROBE_USB_VID PROBE_USB_PID PROBE_USB_DAP_PID PROBE_USB_CDC_PID)
    unset(${field} CACHE)
    set(${field} "")
endforeach()
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/usb_ids.local.cmake")
    message(FATAL_ERROR "Copy usb_ids.example.cmake to usb_ids.local.cmake and fill in your authorized USB IDs.")
endif()
include("${CMAKE_CURRENT_SOURCE_DIR}/usb_ids.local.cmake")

function(probe_check_id field)
    if(NOT "${${field}}" MATCHES "^0[xX][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]$")
        message(FATAL_ERROR "Set ${field} in usb_ids.local.cmake to 0x followed by four hex digits. No default is provided.")
    endif()
    # The original composite PID may be zero. Both standalone PIDs must be nonzero.
    if(NOT "${field}" STREQUAL "PROBE_USB_PID" AND "${${field}}" MATCHES "^0[xX]0000$")
        message(FATAL_ERROR "${field} cannot be zero. Check usb_ids.local.cmake.")
    endif()
endfunction()

probe_check_id(PROBE_USB_VID)
if("${PROBE_USB_DAP_PID}" STREQUAL "" AND "${PROBE_USB_CDC_PID}" STREQUAL "")
    probe_check_id(PROBE_USB_PID)
    set(probe_dual_ids OFF)
else()
    if(NOT "${PROBE_USB_PID}" STREQUAL "")
        message(FATAL_ERROR "Do not mix PROBE_USB_PID with standalone product IDs.")
    endif()
    probe_check_id(PROBE_USB_DAP_PID)
    probe_check_id(PROBE_USB_CDC_PID)
    string(TOLOWER "${PROBE_USB_DAP_PID}" dap_pid)
    string(TOLOWER "${PROBE_USB_CDC_PID}" cdc_pid)
    if(dap_pid STREQUAL cdc_pid)
        message(FATAL_ERROR "DAP and CDC need distinct product IDs.")
    endif()
    set(probe_dual_ids ON)
endif()
include_directories("${CMAKE_CURRENT_BINARY_DIR}/probe-config")

# Colored  Compiler Output with ninja
add_compile_options (-fdiagnostics-color=always)

include_directories(${CMAKE_CURRENT_SOURCE_DIR})

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(wireless_esp_dap)

# ESP-IDF loads the selected Kconfig mode during project().
if(CONFIG_AIDB_DUAL_USB AND NOT probe_dual_ids)
    message(FATAL_ERROR "Dual USB requires PROBE_USB_DAP_PID and PROBE_USB_CDC_PID in usb_ids.local.cmake.")
elseif(NOT CONFIG_AIDB_DUAL_USB AND probe_dual_ids)
    message(FATAL_ERROR "Composite USB requires PROBE_USB_PID. Enable CONFIG_AIDB_DUAL_USB to use two PIDs.")
endif()
configure_file(components/USBIP/probe_usb_ids.h.in
               "${CMAKE_CURRENT_BINARY_DIR}/probe-config/probe_usb_ids.h" @ONLY)

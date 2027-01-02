# Copy to usb_ids.local.cmake. Use only IDs you are authorized to use.
# Enter each as 0x followed by four hexadecimal digits, inside the quotes.
set(PROBE_USB_VID "")

# Default composite device. Leave this empty for dual USB.
set(PROBE_USB_PID "")

# CONFIG_AIDB_DUAL_USB=y only. Set two distinct, nonzero product IDs.
# Leave both empty for the default composite device.
set(PROBE_USB_DAP_PID "")
set(PROBE_USB_CDC_PID "")

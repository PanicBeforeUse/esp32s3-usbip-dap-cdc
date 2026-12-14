set(COMPONENT_ADD_INCLUDEDIRS ". ../../main")
set(COMPONENT_SRCS "MSOS20_descriptor.c usb_handle.c usb_descriptor.c usbip_cdc.c usbip_uart.c")
set(COMPONENT_PRIV_REQUIRES esp_driver_uart esp_driver_gpio)

register_component()

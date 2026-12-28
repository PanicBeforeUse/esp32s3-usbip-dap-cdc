#ifndef __DAP_HANDLE_H__
#define __DAP_HANDLE_H__

#include <stdbool.h>
#include "components/USBIP/usbip_defs.h"

bool dap_start(int affinity);
bool dap_session_ready(void);
void dap_end_session(void);

bool handle_dap_data_request(usbip_stage2_header *header, uint32_t length, unsigned publish);
void handle_swo_trace_response(usbip_stage2_header *header);
void handle_dap_unlink();

// 1 completed, 0 failed, -1 still waiting. NULL consumes a cancelled read.
int fast_reply(uint8_t *buf, uint32_t wait, int dap_req_num);

#endif

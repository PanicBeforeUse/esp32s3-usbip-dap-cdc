#ifndef AIDB_DAP_COMMAND_SIZE_H
#define AIDB_DAP_COMMAND_SIZE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "components/elaphureLink/elaphureLink_protocol.h"

// Include after DAP.h. Keep the USB/IP preflight independent of pin I/O.

// Measure one basic command without touching the target. Both lengths include
// the command byte. The caller enforces the packet budget across all commands.
// Counts on the wire are at most 16 bits and all arithmetic uses size_t.
static bool dap_command_size(const uint8_t *data, size_t available, size_t *request,
                             size_t *response, bool standalone)
{
    if (!available)
        return false;
    size_t in = 1, out = 2;
    switch (data[0]) {
    case ID_DAP_Info:
        if (available < 2)
            return false;
        in = 2;
        out += DAP_InfoLength(data[1]);
        break;
    case ID_DAP_Disconnect: break;
    case ID_DAP_ResetTarget: out = 3; break;
    case ID_DAP_Connect:
    case ID_DAP_SWD_Configure: in = 2; break;
    case ID_DAP_HostStatus:
    case ID_DAP_Delay: in = 3; break;
    case ID_DAP_SWJ_Clock: in = 5; break;
    case ID_DAP_TransferConfigure:
    case ID_DAP_WriteABORT: in = 6; break;
    case ID_DAP_SWJ_Pins: in = 7; break;
    case ID_DAP_JTAG_IDCODE:
        in = 2;
        out = 6;
        break;
    case ID_DAP_JTAG_Configure:
        // DAP_config.h has eight TAP slots. IR shifting subtracts one bit.
        if (available < 2 || data[1] > 8 || available < 2u + data[1])
            return false;
        in = 2u + data[1];
        for (size_t i = 2; i < in; ++i)
            if (data[i] == 0)
                return false;
        break;
    case ID_DAP_SWJ_Sequence:
        if (available < 2)
            return false;
        in = 2 + (data[1] ? (data[1] + 7u) / 8 : 32);
        break;
    case ID_DAP_SWD_Sequence:
    case ID_DAP_JTAG_Sequence:
        if (available < 2)
            return false;
        in = 2;
        for (unsigned i = 0; i < data[1]; ++i) {
            if (in >= available)
                return false;
            uint8_t seq = data[in++];
            unsigned bits = seq & 0x3fu;
            unsigned bytes = bits ? (bits + 7) / 8 : 8;
            // Bit 7 captures data. JTAG always shifts in TDI as well.
            if (seq & 0x80u)
                out += bytes;
            if (data[0] == ID_DAP_JTAG_Sequence || !(seq & 0x80u))
                in += bytes;
        }
        break;
    case ID_DAP_Transfer:
        if (available < 3)
            return false;
        in = out = 3;
        for (unsigned i = 0; i < data[2]; ++i) {
            if (in >= available)
                return false;
            uint8_t flags = data[in++];
            bool read = (flags & DAP_TRANSFER_RnW) != 0;
            bool match = (flags & (read ? DAP_TRANSFER_MATCH_VALUE : DAP_TRANSFER_MATCH_MASK)) != 0;
            if (!read || match)
                in += 4;
            if (read && !match)
                out += 4;
            if (!match && (flags & DAP_TRANSFER_TIMESTAMP))
                out += 4;
        }
        break;
    case ID_DAP_TransferBlock: {
        if (available < 5)
            return false;
        size_t words = data[2] | ((size_t)data[3] << 8);
        in = 5;
        out = 4;
        if (data[4] & DAP_TRANSFER_RnW)
            out += 4 * words;
        else
            in += 4 * words;
        break;
    }
    default:
        // A standalone, unsupported ID still gets the normal DAP_Invalid
        // response. Never infer its length inside a batch or as a trigger.
        if (!standalone)
            return false;
        out = 1;
        break;
    }
    if (in > available)
        return false;
    *request = in;
    *response = out;
    return true;
}

// Check the entire batch before publishing even its first operation. Fixed-size
// host reports can include trailing padding. A normal trigger has no prefix.
static bool dap_packet_valid(const uint8_t *data, size_t length, bool queued)
{
    if (!length || length > DAP_PACKET_SIZE)
        return false;
    unsigned count = 1;
    size_t total = 0;
    // An elaphureLink passthrough uses four bytes in both directions.
    // Unwrap once and validate the inner command against the reduced budget.
    if (*data == ID_DAP_Vendor8) {
        if (queued || length < 4)
            return false;
        if (data[1] != EL_NATIVE_COMMAND_PASSTHROUGH)
            return data[1] == EL_VENDOR_SCOPE_ENTER || data[1] == EL_VENDOR_SCOPE_EXIT;
        size_t payload = ((size_t)data[2] << 8) | data[3];
        if (!payload || payload > length - 4)
            return false;
        data += 4;
        length = payload;
        total = 4;
    }
    if (*data == ID_DAP_QueueCommands || *data == ID_DAP_ExecuteCommands) {
        if (length < 2)
            return false;
        count = data[1];
        data += 2;
        length -= 2;
        total += 2;
    }
    while (count--) {
        size_t in, out;
        if (!dap_command_size(data, length, &in, &out, !queued && total == 0) ||
            out > DAP_PACKET_SIZE - total)
            return false;
        data += in;
        length -= in;
        total += out;
    }
    return true;
}

#endif

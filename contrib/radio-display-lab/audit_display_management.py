"""Hash-bound, read-only inspection of MR19.9 ARM notification descriptors.

Does not execute firmware, send AT/SDS commands, or access CPS or a radio.
Instruction interpretation is documented in DISPLAY-MANAGEMENT-AUDIT.md.
"""

import argparse
import hashlib
import json
from pathlib import Path
import struct


IMAGE_HASH = "db6290ae598436e2e568eda0a2604ef349ed1675f71dca1889abd7e73dc46a88"


def audit(path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != IMAGE_HASH:
        raise ValueError("Unexpected image: this audit only covers the inspected MR19.9 teds_app")

    def words(address, count=1):
        # .data has a different file/VA mapping from .text/.rodata.
        bias = 0x10000 if 0x6C4000 <= address < 0x6D3B08 else 0x8000
        return struct.unpack_from("<" + "I" * count, data, address - bias)

    def string(address):
        return data[address - 0x8000:].split(b"\0", 1)[0].decode("ascii")

    def check(condition, label):
        if not condition:
            raise ValueError("Descriptor mismatch: " + label)

    commands = []
    for ident, entry, expected in [(0x59, 0x5E5C68, "+MCDNCN"),
                                   (0x5A, 0x5E5C70, "+MCDNTN"),
                                   (0x5B, 0x5E5C78, "+MCDNR")]:
        number, pointer = words(entry, 2)
        check(number == ident and string(pointer) == expected, expected)
        commands.append({"command": expected, "id": hex(ident), "entry": hex(entry)})

    check(words(0x5E7010, 2) == (0x01000059, 0x5E699D), "MCDNCN test descriptor")
    check(words(0x5E7018, 2) == (0x0100005A, 0x5E69B7), "MCDNTN test descriptor")
    ranges = {"MCDNCN": string(0x5E699D), "MCDNTN": string(0x5E69B7)}
    check(ranges["MCDNCN"] == "(1-42 chars),(1-14 chars)", "MCDNCN ranges")
    check(ranges["MCDNTN"] == "(1-42 chars),(1-14 chars),(1-300),(0-8)", "MCDNTN ranges")

    methods = {"MCDNCN": (0x5E7318, 0x6EE84),
               "MCDNTN": (0x5E7408, 0x6F2A8),
               "MCDNR": (0x5E74E8, 0x6F71C)}
    for name, (table, method) in methods.items():
        check(words(table + 0x34)[0] == method, name + " method pointer")
    check(words(0x6EFB0)[0] == 0x08000059, "MCDNCN set constructor")
    check(words(0x6F424)[0] == 0x0800005A, "MCDNTN set constructor")
    check(words(0x6F7AC)[0] == 0x0200005B, "MCDNR execute constructor")

    group = words(0x5E5860, 3)
    limited = words(0x5E5E04, 21)
    check(group == (0x59, 0x5B, 0x5A), "Notification membership")
    check(all(ident in limited for ident in group), "Limited command set")
    check(words(0x751C0)[0] == 0xE3A01025, "Flag 0x25 argument to permission getter")
    check(string(0x5E73F0) == "Remote Notice", "Default title")

    # The AT request class is translated to event group 0x0d, not 0x06.
    check(words(0x6C7200, 3) == (0x2B, 0x601686, 0x2056A8), "Ergo task descriptor")
    check(string(0x601686) == "TASK_ERGO", "Ergo task name")
    routes = []
    for entry in (0x611F14, 0x6124F0, 0x6129E8, 0x61308C, 0x61372C, 0x613C68):
        for offset, event, handler in ((-12, 0x0D190000, 0x19C99C),
                                       (0, 0x0D180000, 0x19C914),
                                       (12, 0x0D1A0000, 0x19C8EC)):
            row = words(entry + offset, 3)
            check(row[:2] == (event, handler), "UI event route at " + hex(entry + offset))
            routes.append({"entry": hex(entry + offset), "event": hex(event),
                           "handler": hex(handler), "next_state_byte": row[2]})

    edges = [
        (0x6EF08, 0x4259C, True), (0x6F354, 0x4259C, True),
        (0x6F730, 0x4259C, True), (0x425BC, 0x424A4, True),
        (0x205320, 0x2087B0, False), (0x2087D0, 0x2084E0, True),
        (0x2084FC, 0x239A80, True),
        (0x19C950, 0x220048, True), (0x19C960, 0x220048, True),
        (0x19C974, 0x472D9C, True), (0x19C980, 0x20D874, True),
        (0x20D8A4, 0x20D670, True), (0x20D710, 0x38F50C, True),
        (0x38F52C, 0x97194, True), (0x971C0, 0x38F278, True),
        (0x38F28C, 0x38F164, True), (0x38EEE4, 0x384F20, True),
        (0x38E90C, 0x36240, True), (0x362A0, 0x3615C, True),
        (0x36204, 0x46F004, True),
        (0x19C9B0, 0x23A730, True), (0x19CA30, 0x472D9C, True),
        (0x19CA5C, 0x168244, True), (0x1682B8, 0x1680D4, True),
        (0x16812C, 0x167BCC, True), (0x167F2C, 0x46EFDC, True),
        (0x19C8FC, 0x168780, True), (0x19C90C, 0x3DF80, False),
        (0x19C98C, 0x3DFB4, True), (0x19CA80, 0x3DFEC, True),
    ]
    for address, target, link in edges:
        instruction = words(address)[0]
        check(instruction >> 24 == (0xEB if link else 0xEA), "ARM branch encoding")
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(address + 8 + displacement * 4 == target, "ARM branch at " + hex(address))

    selected = {
        0x205298: 0xE3530076,  # masked request class 0xf6 -> 0x76
        0x2087CC: 0xE3A0000D,  # event group 0x0d
        0x19CA3C: 0xE3A0CFFA,  # multiplier 1000 (ARM rotated immediate)
        0x19CA4C: 0xE003039C,  # duration multiply
        0x19C998: 0x0C00024F,  # ordinary notice template
        0x19CA90: 0x0C00024E,  # timed notice template
        0x19C910: 0x008328FC,  # saved timed-modal handle
        0x19CA94: 0x008328FC,
        0x67DDE0: 0x0038EE20,  # ordinary notice enqueue method
        0x67DE1C: 0x0038E84C,  # transient notice creation method
        0x67DE40: 0x0038E918,  # adjusted-this thunk for the same method
        0x6C8DE4: 0x00000030,  # first modal handler ID, .data mapping
        0x6C8DE8: 0x00166F1C,  # first modal dispatcher
    }
    for address, expected in selected.items():
        check(words(address)[0] == expected, "UI instruction/pointer at " + hex(address))
    resources = words(0x612BB0, 8)
    check(resources == (0x02000011, 0x02000021, 0x02000004, 0x02000012,
                        0x0200001E, 0x02000020, 0x02000028, 0x02000039),
          "UI resource selector table")
    priorities = {hex(ident): data[0x63247F - 0x8000 + ident]
                  for ident in (0x30, 0x4C, 0x4D)}
    check(priorities == {"0x30": 40, "0x4c": 19, "0x4d": 15}, "Selected UI priorities")

    # Native SDS-TL transfer sequence. Records are eight words, not seven.
    check(words(0x6861B0, 3) == (0x00C30000, 4, 0x68650C), "SDS-TL variant descriptor")
    check(words(0x68650C, 2) == (0x68632C, 0xA3F3C0), "Transfer descriptor/context")
    check(words(0x68632C, 4) == (0, 0, 4, 0x6861BC), "Transfer sequence")
    field_layout = [
        ("pid", 0x6861BC, 0x68641C, 0, 8),
        ("message_type", 0x6861DC, 0x686428, 1, 4),
        ("delivery_report_request", 0x6861FC, 0x686434, 2, 2),
        ("service_selection_or_short_report", 0x68621C, 0x686440, 3, 1),
        ("storage", 0x68623C, 0x68644C, 4, 1),
        ("message_reference", 0x68625C, 0x686458, 5, 8),
    ]
    for name, row_address, primitive, offset, width in field_layout:
        selector = 0x00040001 if name == "message_reference" else 0xFFFF0001
        check(words(row_address, 8) == (selector, 0, 0, 0x00FF0000, 0,
                                       primitive, offset, 2), name + " schema row")
        check(words(primitive, 3) == (0, (width << 16) | 1, 0), name + " bit width")
    check(words(0x6862DC, 8) == (0xFFFF0001, 0, 0, 0x00FF0000, 0,
                               0x6864C4, 0x24, 3), "Dynamic application bit-buffer row")
    check(words(0x6864C4, 3) == (0, 0x00500004, 0), "Bit-buffer descriptor")
    check(words(0x6862FC, 8) == (0,) * 8, "Transfer sequence terminator")

    framing_words = {
        0x645C0: 0xE3A0300D,  # CR terminator
        0x645D0: 0xE3A0301A,  # Ctrl-Z terminator
        0x6481C: 0xE5D43078,  # first application octet
        0x64820: 0xE3530000,  # reject 0
        0x64828: 0xE35300FF,  # reject 255
        0x64954: 0xE2462001,  # copy length minus tag
        0x64958: 0xE2841079,  # AT string starts after tag
        0x649E8: 0xE2841078,  # save tag separately for response
        0x495AC: 0xE3A01021,  # independent configured PID getter
        0x495BC: 0xE5C40004,  # request PID field
        0x3CE510: 0xE5D51004,  # PID -> serializer context
        0x3CE518: 0xE5C21000,
        0x3CE558: 0xE285106C,  # original application bit buffer
        0x3DE954: 0xE7963003,  # dynamic buffer pointer
        0x3DE958: 0xE1D330B0,  # dynamic bit count; 0x50 is not a fixed payload size
    }
    for address, expected in framing_words.items():
        check(words(address)[0] == expected, "SDS framing word at " + hex(address))
    framing_edges = [(0x645F4, 0xD08C), (0x64604, 0xD08C),
                     (0x64960, 0xD458), (0x64A04, 0x6A1AC),
                     (0x4962C, 0x49974), (0x3CE574, 0x3DFA88)]
    for address, target in framing_edges:
        instruction = words(address)[0]
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(instruction >> 24 == 0xEB and address + 8 + displacement * 4 == target,
              "SDS framing branch at " + hex(address))

    # Incoming TL indication: native bit-buffer -> message object -> PEI primitive -> AT.
    inbound_words = {
        0x3CDCD4: 0xE5832024,  # shared application buffer -> transfer context+0x24
        0x3DD584: 0x003DD6D4,  # generic decoder operation 3 = raw bit copy
        0x3CEB20: 0xE5D63000,  # PID exported separately
        0x3CEB28: 0xE5C43001,
        0x3CEBC0: 0xE5961024,  # context application pointer
        0x3CEBC4: 0xE2840064,  # indication-body bit buffer at +0x64
        0x3CEBC8: 0xE3A02F59,  # copy 0x164 bytes, including bit-buffer header
        0x35EB10: 0xE2805008,  # received message view -> indication body
        0x3664B0: 0x00677B58,  # constructor vtable base; primary methods start at +8
        0x366444: 0xE2851064,  # constructor source: indication body+0x64
        0x677BB0: 0x0036620C,  # primary vtable+0x50: fillSigStruct
        0x3662AC: 0xE3A02F59,
        0x3662B0: 0xE2851018,  # object bit buffer+0x18
        0x3662BC: 0xE284006C,  # exported primitive bit buffer+0x6c
        0x353774: 0xE2840008,  # relay copies primitive to allocation+8
        0x5EA37C: 0x0007C930,  # request handler ParseRemoteControlledMsg
        0x5E3644: 0x000646E0,  # RCSDS input method
    }
    for address, expected in inbound_words.items():
        check(words(address)[0] == expected, "SDS inbound word at " + hex(address))
    inbound_edges = [
        (0x3CEFC0, 0x3DF96C, True), (0x3DFA78, 0x3DD054, True),
        (0x3D08CC, 0x3CEACC, True), (0x3CEBCC, 0xD440, True),
        (0x35EB40, 0x366360, True), (0x36644C, 0xD440, True),
        (0x3662C4, 0xD440, True), (0x35377C, 0xD440, True),
        (0x35730C, 0x353748, False),
    ]
    for address, target, link in inbound_edges:
        instruction = words(address)[0]
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(instruction >> 24 == (0xEB if link else 0xEA)
              and address + 8 + displacement * 4 == target,
              "SDS inbound branch at " + hex(address))

    response_words = {
        0x64708: 0xE3500001, 0x64710: 0xE5D43013, 0x64714: 0xE3530001,
        0x64718: 0x1A0000C5,  # configured encrypted-only branch -> silent return
        0x64810: 0xE3590E7D,  # 2000 authorized-sender entries
        0x649C0: 0xE5953044, 0x649C4: 0xE3530000, 0x649C8: 0x1A000019,
        0x648AC: 0xE3A01022, 0x648BC: 0xE3500000,  # service permission
        0x751C0: 0xE3A01025, 0x752EC: 0xE3A01022, 0x7535C: 0xE3A01023,
        0x46DD8: 0xE2509000, 0x46DDC: 0x1AFFFF27,
        0x46A68: 0xE3A01004,  # rejected command filter -> SendError(4)
        0x5E9070: 0x0007A0E0,  # TERMINAL_DEFAULT SendError delegate
        0x5E7838: 0x00070B78,  # formatter SendError
        0x69F54: 0xE5C43019,  # preserve original K
        0x6A0D4: 0xE3E0307F, 0x6A0D8: 0xE5C03001,  # prefix service octet 0x80
        0x6A03C: 0xE2833001, 0x6A13C: 0xE5D43008, 0x6A144: 0xE2833001,
        0x69F18: 0xE3A01002, 0x69EFC: 0xE3E03000, 0x69F00: 0xE5C03000,
        0x6A1E0: 0xE3A01023,  # Limited/Full response path selector
        0x495D4: 0xE59F2100, 0x495F8: 0xE5C45009,  # independent outgoing TL reference
    }
    for address, expected in response_words.items():
        check(words(address)[0] == expected, "SDS admission/response word at " + hex(address))
    check(words(0x5E4B20, 4) == (0x6A2A8, 0x6A260, 0x6A24C, 0x6A214),
          "SDS response data/end/special/begin methods")
    check(words(0x5E7EE8)[0] == 0x752D0, "Remote command permission method")
    check(words(0x5E78E8 + 0x14)[0] == 0x71844, "Authorized-sender list getter")
    encryption_labels = [string(pointer) for pointer in words(0x5EA360, 3)]
    check(encryption_labels == ["ETE_SDS_CLEAR", "ETE_SDS_ENCRYPTED", "ETE_SDS_DEFAULT"],
          "Incoming encryption enum labels")
    check(string(0x5E7812) == "+CME ERROR: ", "Numeric AT error prefix")
    check(string(0x663C7D) == "OK", "Positive AT result literal")
    check(string(0x60FD5C) == "%d", "Decimal error formatting")
    check(words(0x496DC)[0] == 0x6C5168, "Outgoing SDS reference-counter literal")
    response_edges = [
        (0x46DE0, 0x46A64, False), (0x70B90, 0x70AF4, True),
        (0x70B20, 0x70A14, True), (0x70A3C, 0x4333C, True),
        (0x70B38, 0x703C8, True), (0x7042C, 0x70348, True),
        (0x6A2B8, 0x6A1AC, False), (0x6A28C, 0x6A1AC, True),
        (0x6A210, 0x69E94, False), (0x6A208, 0x6A3E0, False),
        (0x6A070, 0x49440, True), (0x69C9C, 0x49440, True),
        (0x69CE8, 0x69C40, False), (0x6A168, 0x69B44, True),
        (0x6A170, 0x69CBC, True),
    ]
    for address, target, link in response_edges:
        instruction = words(address)[0]
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(instruction >> 24 == (0xEB if link else 0xEA)
              and address + 8 + displacement * 4 == target,
              "SDS admission/response branch at " + hex(address))

    # UI confirmations use a different singleton from the AT object factory.
    # 0x6d4498 is initialized by AT task startup; 0x6d449c is the factory.
    ui_result_words = {
        0x3DE24: 0x006D4498, 0x3F9EC: 0x006D449C,
        0x6C407C: 0x00011198, 0x6C517C: 0x006D85E8,
        0x111C0: 0x005EAE50, 0x111BC: 0x006D85E8,
        0x5EAE78: 0x0007EAB0,  # fallback callback is a no-op
        0x5EAEE8: 0x0007F174,  # active timed-notice confirmation
        0x7F190: 0xE3A01028, 0x7F19C: 0xE5C34000,
        0x7EDB8: 0xE3A030F7, 0x7EDCC: 0xE5C0600C, 0x7EDD0: 0xE2846010,
        0x65368: 0x000654F4, 0x654F8: 0xE3A01015,
        0x78588: 0xE58430A0, 0x78594: 0xE58430A8, 0x785A0: 0xE58430B0,
        0x78958: 0x00077E78, 0x7895C: 0x00077E50, 0x78960: 0x00077E28,
        0x5E1A48: 0x0005BCA0, 0x5E1988: 0x0005BBB4, 0x5E1AC8: 0x0005BD8C,
        0x5BCA4: 0xE5D13010, 0x5BCE0: 0xE3A01003, 0x5BD14: 0x0000029A,
        0x5E9068: 0x00079FAC, 0x5E7830: 0x00070854,
        0x19C9B8: 0x03A00001, 0x19CA74: 0xE2700001, 0x19CA78: 0x33A00000,
        0x7F234: 0xE3A04000, 0x7F248: 0xE5C34000,  # remove confirmation always zero
        0x1687E4: 0xE3500009, 0x167B24: 0xE3500000,
    }
    for address, expected in ui_result_words.items():
        check(words(address)[0] == expected, "UI result word at " + hex(address))
    check(words(0x6C7140, 3) == (0x28, 0x601554, 0x43898), "AT confirmation task descriptor")
    check(string(0x601554) == "ATCMD_TASK", "AT confirmation task name")
    confirmation_routes = []
    for subtype, target, ident in [(0x28, 0x654F4, 0x15),
                                   (0x2C, 0x654E0, 0x14),
                                   (0x2D, 0x65508, 0x16)]:
        entry = 0x652D0 + (subtype - 2) * 4
        check(words(entry)[0] == target, "UI confirmation route " + hex(subtype))
        check(words(target + 4)[0] == (0xE3A01000 | ident),
              "UI confirmation result ID " + hex(subtype))
        confirmation_routes.append({"internal_subtype": hex(subtype),
                                    "table_entry": hex(entry), "result_id": hex(ident)})
    check("ERGO_MCDNTN_RESP_CMD.cpp" in string(0x5E19F4), "Timed UI result source name")
    ui_result_edges = [
        (0x438A0, 0x3DE0C, True), (0x3DE14, 0x7ED7C, True),
        (0x19CA80, 0x3DFEC, True), (0x7F194, 0x7ED9C, True),
        (0x7F1BC, 0x30D124, True), (0x45BE4, 0x44EE4, True),
        (0x44F24, 0x44E44, False), (0x44E5C, 0x44D34, True),
        (0x658AC, 0x652B0, False), (0x77E6C, 0x5BD18, True),
        (0x77E94, 0x5BC2C, True), (0x77E44, 0x5BDDC, True),
        (0x7086C, 0x70440, True), (0x70488, 0x703C8, True),
        (0x19CA70, 0x1687D0, True), (0x1687D8, 0x167AD4, True),
        (0x167B20, 0x239988, True),
    ]
    for address, target, link in ui_result_edges:
        instruction = words(address)[0]
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(instruction >> 24 == (0xEB if link else 0xEA)
              and address + 8 + displacement * 4 == target,
              "UI result branch at " + hex(address))

    def transfer(pid, reference, application):
        # Only the no-storage, all-zero control field variant is reconstructed here.
        values = (pid, 0, 0, 0, 0, reference)
        bits = "".join(format(value, "0" + str(field[4]) + "b")
                       for value, field in zip(values, field_layout))
        check(len(bits) == 24, "Three-octet transfer prefix")
        return int(bits, 2).to_bytes(3, "big") + application

    # Independent historical IQ/CRC controls, not Remote Control trials.
    controls_path = Path(__file__).with_name("rf") / "control-decoded.json"
    historical = json.loads(controls_path.read_text(encoding="utf-8"))
    verified_controls = []
    for message in historical["decoded_messages"]:
        cmce = message["cmce"]
        application = b"\x01" + cmce["text"].encode("ascii")
        rebuilt = transfer(cmce["pid"], cmce["message_reference"], application)
        check(message["physical_crc_valid"] and rebuilt.hex() == cmce["sds_hex"],
              "Historical IQ SDS-TL header: " + cmce["text"])
        verified_controls.append({"text": cmce["text"], "sds_hex": rebuilt.hex()})
    check(len(verified_controls) == 3, "Three historical RF controls")

    candidates = []
    for reference, tag, purpose, command in [
        (1, 1, "Parameter-range query; no notification", "AT+MCDNTN=?"),
        (2, 2, "Create timed notice", 'AT+MCDNTN="LOCAL LAB","LAB",5,0'),
        (3, 3, "Remove saved timed notice", "AT+MCDNR"),
    ]:
        application = bytes([tag]) + command.encode("ascii") + b"\r"
        payload = transfer(224, reference, application)

        # Offline layout consistency model of the inspected copies, NOT ARM execution,
        # routing/authorization emulation, or evidence that a radio accepted a command.
        bits = "".join(format(octet, "08b") for octet in payload)
        decoded, cursor = {}, 0
        for name, _, _, _, width in field_layout:
            decoded[name] = int(bits[cursor:cursor + width], 2)
            cursor += width
        check(decoded == {"pid": 224, "message_type": 0, "delivery_report_request": 0,
                          "service_selection_or_short_report": 0, "storage": 0,
                          "message_reference": reference}, "Candidate TL header decode")
        bit_buffer = bytearray(0x164)
        after_tl = payload[cursor // 8:]
        check(len(after_tl) + 4 <= len(bit_buffer), "Candidate buffer capacity")
        struct.pack_into("<H", bit_buffer, 0, len(after_tl) * 8)
        bit_buffer[4:4 + len(after_tl)] = after_tl  # bit offset stays zero
        indication = bytearray(0x1C8)
        indication[0x64:0x1C8] = bit_buffer
        indication[1] = decoded["pid"]
        message_object = bytearray(0x188)
        message_object[0x18:0x17C] = indication[0x64:0x1C8]
        primitive = bytearray(0x310)
        primitive[0x6C:0x1D0] = message_object[0x18:0x17C]
        at_message = bytearray(0x318)
        at_message[8:] = primitive
        received_bytes = struct.unpack_from("<H", at_message, 0x74)[0] >> 3
        received_tag = at_message[0x78]
        received_command = bytes(at_message[0x79:0x78 + received_bytes])
        check(received_tag == tag and received_tag not in (0, 255), "Preserved request tag")
        check(received_command == command.encode("ascii") + b"\r",
              "Command and CR preserved through inbound layout")
        candidates.append({"purpose": purpose, "command": command,
                           "pid": 224, "message_reference": reference,
                           "opaque_request_tag": tag, "application_hex": application.hex(),
                           "sds_user_data_hex": payload.hex(),
                           "sds_user_data_bits": len(payload) * 8,
                           "inbound_layout_consistency": {
                               "application_bits_after_tl": len(after_tl) * 8,
                               "tag_at_at_message_offset": "0x78",
                               "command_at_at_message_offset": "0x79",
                               "tag_and_command_cr_preserved": True,
                               "scope": "Static layout model, not firmware execution or authorization"},
                           "status": "Reconstructed candidate; not transmitted"})

    return {
        "scope": "Static descriptors and selected opcodes; not firmware execution or an RF test",
        "image_sha256": IMAGE_HASH,
        "commands": commands,
        "test_responses": ranges,
        "method_pointers": {name: hex(pair[1]) for name, pair in methods.items()},
        "notification_group": [hex(value) for value in group],
        "limited_set_contains_notification_group": True,
        "permission_flag_id": "0x25",
        "default_title": string(0x5E73F0),
        "ui_routes": routes,
        "verified_ui_branches": len(edges),
        "verified_selected_ui_words": len(selected),
        "ui_resource_selection": [hex(value) for value in resources],
        "selected_priority_ranks": priorities,
        "timed_duration_multiplier": 1000,
        "removal_target": "Saved timed-modal handle at 0x8328fc; ordinary MCDNCN removal not established",
        "admission_and_response": {
            "verified_selected_words": len(response_words),
            "verified_branches": len(response_edges),
            "encryption_labels": encryption_labels,
            "authorized_sender_scan_slots": 2000,
            "silent_early_returns": ["Encrypted-only mismatch", "No authorized sender match",
                                     "Command buffer occupied", "K is 0 or 255",
                                     "Additional global predicate 0x14c2f0 is true"],
            "service_off": "Incoming AT string is not enqueued; immediate final response not established",
            "command_filter_denial": "+CME ERROR: 4 through SendError/formatter; not a unique diagnosis",
            "normal_application_reply": "Saved K | byte(0x80 + fragment counter) | AT text",
            "completion": "AT result text; no independent last-fragment bit established",
            "special_type4_reply": "0xff | text; separate branch, not the default command-error format",
            "outgoing_tl_reference": "New counter at 0x6c5168, not an echo of the request TL reference",
            "line_separators": "Read from AT parameter IDs 0x5e and 0x5d; exact live bytes not established",
            "limits": ["No RF reply observed", "Official K name unresolved",
                       "UI result-to-status path statically traced; visible pixels/audio untested",
                       "Global predicate purpose unresolved",
                       "PIN requirement not established or excluded by this partial admission trace"],
        },
        "ui_confirmation": {
            "verified_selected_words": len(ui_result_words),
            "verified_branches": len(ui_result_edges),
            "routes": confirmation_routes,
            "callback": "AT startup installs vtable0x5eaec0 at global0x6d4498; this is not factory0x6d449c",
            "timed_result_message": "Internal class0xf7/subtype0x28/body[0]=status -> AT task0x28",
            "timed_outcomes": {
                "0": "OK: saved modal handle resolves to a registered handler0x30..0x39",
                "1": "+CME ERROR: 3: UI priority refusal or failed modal-handle validation",
                "other": "+CME ERROR: 666: unexpected internal status",
            },
            "ordinary_outcomes": "0 -> OK for queue acceptance; 1 -> CME3, not proof of final rendering",
            "remove_outcome": "UI callback always sends status0 -> OK, including when no saved modal handle resolves",
            "limits": ["Codes3/4 are not globally unique diagnostics", "No foreground visibility/audio trial",
                       "No firmware execution; static source-byte checks only", "Installed MR15.2 not inspected"],
        },
        "sds_framing": {
            "scope": "SDS type-4 user data, not a complete CMCE/MAC/RF frame",
            "no_storage_prefix": "PID | 00 | message_reference (three octets)",
            "application": "opaque tag 1..254 | ASCII AT command | CR or Ctrl-Z",
            "opaque_tag_official_name": "Unresolved; saved and echoed by response path",
            "pid_source": "224 in earlier CPS documents; not freshly read from a radio",
            "verified_selected_words": len(framing_words),
            "verified_branches": len(framing_edges),
            "incoming_adapter": {
                "class": "MsgSdsType4TLInd",
                "primary_vtable": "0x677b60",
                "export_method": "vtable+0x50 -> 0x36620c (fillSigStruct)",
                "copy_path": "TL buffer -> indication+0x64 -> object+0x18 -> primitive+0x6c -> AT+0x74",
                "application_starts_at_at_message": "0x78; next octet 0x79 starts AT string",
                "verified_words": len(inbound_words),
                "verified_branches": len(inbound_edges),
                "limit": "Conditional receive route; radio service configuration and authorization not executed",
            },
            "header_fields": [{"name": field[0], "bits": field[4]} for field in field_layout],
            "historical_iq_header_controls": verified_controls,
            "candidate_vectors": candidates,
        },
        "limits": ["Installed MR15.2 was not inspected",
                   "SDS user data and incoming copy route statically traced; no radio acceptance established",
                   "No Remote Control trial, response, or authentication established on a radio",
                   "Opaque request tag official name remains unresolved",
                   "No proof of display over an ongoing group call",
                   "Ordinary notice queue-to-creation asynchronous link not fully traced",
                   "Timer scheduler unit and exact resource visuals not independently confirmed",
                   "Named codeplug-field/offset mapping remains unverified"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Previously extracted MR19.9 teds_app")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.image)
    except (OSError, ValueError, struct.error) as error:
        parser.exit(1, str(error) + "\n")
    text = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()

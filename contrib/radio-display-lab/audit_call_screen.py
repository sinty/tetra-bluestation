"""Read-only, hash-bound checks of the reconstructed MR19.9 caller-label path.

Checks ARM branch encodings, pointers, selected instructions, and optionally
the DSP caller-number conversion tables in the original AIS segment. Does not
execute firmware, emulate a radio, or access CPS, USB, COM, or the network.
"""

import argparse
import hashlib
import json
from pathlib import Path
import struct


IMAGE_HASH = "db6290ae598436e2e568eda0a2604ef349ed1675f71dca1889abd7e73dc46a88"


def audit_dsp(segment):
    # Reuse the existing hash-bound AIS reader; this never runs DSP code.
    from audit_ss_schema import Image

    image = Image(segment)

    def read(address, count):
        for base, size, start in image.sections:
            if base <= address and address + count <= base + size:
                offset = start + address - base
                return image.data[offset:offset + count]
        raise ValueError("DSP address outside AIS sections: " + hex(address))

    def check(condition, description):
        if not condition:
            raise ValueError("DSP mismatch: " + description)

    # TI C initialization records: bytes are copied to their destination at
    # startup. The printable strings in this area are initializers, not the
    # addresses used by the lookup instructions.
    position = 0xC39C0000
    records = []
    while position < 0xC39DC0F0:
        size, destination = image.words(position, 2)
        check(0 < size <= 0x100000 and position + 8 + size <= 0xC39DC0F0,
              "C initialization record bounds")
        records.append((position, size, destination))
        position += 8 + ((size + 7) & ~7)
    check(position == 0xC39DC0F0 and image.words(position, 1) == (0,),
          "C initialization terminator")
    check(len(records) == 2520, "C initialization record count")
    check((0xC39D99E0, 17, 0xC307ED78) in records, "external digit table destination")
    check((0xC39D99C0, 17, 0xC307ED60) in records, "DTMF table destination")
    alphabet = read(0xC39D99E8, 17)
    check(alphabet == b"0123456789*#+???\0", "external digit alphabet")
    check(read(0xC39D99C8, 17) == b"0123456789*#ABCD\0", "separate DTMF alphabet")

    checks = {
        0xC34BD290: 0x9476BC2A,  # numeric table low half
        0xC34BD294: 0x946183EA,  # numeric table high half
        0xC34BD2B8: 0xC212980A,  # high nibble extraction
        0xC34BD2C0: 0x0495EF5A,  # low nibble mask
        0xC34BD2C8: 0x02110AA6,  # nibble indexes character table
        0xC3117308: 0x04000CA8,  # capacity 25
        0xC3117320: 0x174BE813,  # call nibble converter
        0xC39DEA80: 0xC3309EE8,  # type35 selects this Ergo builder
        0xC3309F18: 0x02017D42,  # source string N+44
        0xC3309F54: 0x01BEA2F5,  # output presence flag SP+84
    }
    for address, expected in checks.items():
        check(image.words(address, 1) == (expected,), "instruction/pointer " + hex(address))
    check(read(0xC3117310, 2) == b"\x26\x26", "converter uses numeric mode 1")
    check(image.words(0xC38FEFD0, 3) == (0, 0x0060000C, 1),
          "external-number primitive descriptor")
    for address in (0xC3921760, 0xC3928FB8):
        field = image.words(address, 8)
        check(field[3] == 0x00020000 and field[5] == 0xC38FEFD0,
              "D-SETUP / D-TX GRANTED external-number IE 2")

    printable = alphabet[:-1].decode("ascii")
    return {
        "scope": "Static table/instruction checks; not DSP emulation or an RF test",
        "segment_sha256": hashlib.sha256(image.data).hexdigest(),
        "cinit_records": len(records),
        "runtime_digit_table": "0xc307ed78",
        "digit_table_initializer": "0xc39d99e8",
        "nibble_map": {format(index, "x"): character for index, character in enumerate(printable)},
        "numeric_converter": "0xc34bd260",
        "numeric_mode_call": "0xc3117320",
        "callsigns_representable_by_this_table": {
            name: all(character in printable for character in name)
            for name in ("R2BMP", "RY3ACK", "TESTA", "2503492")
        },
        "message_layout": {
            "ergo_message_base": "SP+24",
            "caller_address": "SP+60 = message+0x24",
            "string_present": "SP+84 = message+0x3c",
            "string_data": "SP+88 = message+0x40",
        },
        "limits": [
            "Intervening TNCC dispatcher/context construction not exhaustively traced",
            "Value loaded through 0xc3059bec is unresolved; no sentinel SSI is asserted",
            "This numeric path does not exclude every vendor name mechanism",
        ],
    }


def audit(path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != IMAGE_HASH:
        raise ValueError("Unexpected image: requires the inspected MR19.9 teds_app")

    def word(address):
        return struct.unpack_from("<I", data, address - 0x8000)[0]

    def check(condition, description):
        if not condition:
            raise ValueError("Mismatch: " + description)

    def branch(address, target, link=True):
        instruction = word(address)
        check(instruction >> 24 == (0xEB if link else 0xEA), "ARM B/BL encoding")
        displacement = instruction & 0xFFFFFF
        if displacement & 0x800000:
            displacement -= 0x1000000
        check(address + 8 + displacement * 4 == target, "branch at " + hex(address))

    edges = [
        (0x1AA09C, 0x1A8774, True),
        (0x1A87E0, 0x202AF8, True),
        (0x202B0C, 0x202A48, False),
        (0x1C0ED0, 0x202F64, True),
        (0x1C0F78, 0x202B14, True),
        (0x1C0F90, 0x128C6C, True),
        (0x128C9C, 0x126960, True),
        (0x126980, 0x126850, True),
        (0x1C0FB0, 0x128360, True),
        (0x12838C, 0x1266B8, True),
        (0x1266D8, 0x12602C, True),
        (0x126764, 0x300AA8, True),
        (0x1C0F5C, 0x1289C0, True),
        (0x1289E0, 0x127390, True),
        (0x127404, 0x1266B8, True),
        (0x1C0FF8, 0x300AA8, True),
        (0x1C1128, 0x20436C, True),
        (0x2043A4, 0x203A08, True),
        (0x1C1194, 0x204320, True),
        (0x204358, 0x203A08, True),
        (0x1C1098, 0x3000EC, True),
        (0x1C10B8, 0x3000EC, True),
        (0x1C11C0, 0x3000EC, True),
        (0x1C1C2C, 0x1C1AB8, True),
        (0x1C1C44, 0x1C0E70, True),
        (0x1C6458, 0x1C0E70, True),
        (0x1E1E04, 0x1C1B6C, False),
        (0x1E1E3C, 0x1C0E70, False),
        (0x12586C, 0x128F24, True),
        (0x128EB4, 0x16A338, False),
        (0x16A358, 0x16A298, True),
    ]
    for address, target, link in edges:
        branch(address, target, link)

    expected_words = {
        0x1A87D8: 0xE2840024,  # add r0, r4, #0x24: incoming address
        0x1A8854: 0x006CACF4,  # current canonical address
        0x1C11EC: 0x006CAC94,  # cached contact alias
        0x1C11F0: 0x006CACF4,
        0x1C11F4: 0x006CACB0,  # address associated with the alias
        0x1C0FA8: 0xE3A0200D,  # name capacity: 13 16-bit units
        0x1C1094: 0xE3A0300C,  # formatted alias precision: 12
        0x1C10A0: 0xE3A0300C,
        0x1C1AC8: 0xE5D03212,  # runtime display option +0x212
        0x1C1ACC: 0xE3530001,  # group option 1
        0x1C1AEC: 0xE5D03212,
        0x1C1AF0: 0xE3530002,  # group option 2
        0x16D874: 0xE3530001,  # private option 1
        0x16D8B0: 0xE3530003,  # private option 3
        0x6183FC: 0x001E1DEC,  # registered UI label composer
        0x6183F0: 0x001E1E24,  # registered UI label formatter
        0x128F40: 0x006044F0,  # contact text-provider vtable
        0x604500: 0x00128E98,  # virtual name method at vtable +0x10
    }
    for address, expected in expected_words.items():
        check(word(address) == expected, "instruction/pointer at " + hex(address))

    check(data[0x616D70 - 0x8000:0x616D78 - 0x8000] == b"%S %.*S\0", "alias format")
    check(word(0x128CA8) == 0x804A90, "address-book object pointer")

    return {
        "scope": "Static branch/pointer checks, not firmware execution or an RF experiment",
        "image_sha256": IMAGE_HASH,
        "verified_branches": len(edges),
        "verified_selected_words": len(expected_words) + 1,
        "group_label_formatter": "0x1c0e70",
        "contact_lookup": "0x128c6c",
        "contact_name_copy": "0x128360 -> 0x1266b8",
        "numeric_fallback": "0x20436c / 0x204320 -> 0x203a08",
        "name_precision_in_this_branch": 12,
        "display_option": {
            "runtime_offset": "0x212",
            "group_values": [1, 2],
            "private_values": [1, 3],
            "named_mapping": "Consistent with CPS PTT ID; DBF offset mapping not independently decoded",
        },
        "limits": [
            "Installed MR15.2 not analyzed",
            "No exhaustive scan of indirect writers or all vendor extensions",
            "No established external-name injection path",
            "No patch or radio programming performed",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--dsp-segment", type=Path, help="Optional MR19.9 segment-04-11000000.bin")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.image)
        if args.dsp_segment:
            result["dsp_string_origin"] = audit_dsp(args.dsp_segment)
    except (OSError, ValueError, struct.error) as error:
        parser.exit(1, str(error) + "\n")
    text = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()

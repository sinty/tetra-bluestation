"""Inspect the known MR19.9 DSP image without executing firmware or using CPS.

This is a hash-bound static audit, not a TETRA decoder or a DSP emulator.
Only Python's standard library is used. The extracted image is not distributed.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


SEGMENT_SHA256 = "ecdef80ec060fcd1ddd5cd83042de726de90d6017332d6463010d17fcb416469"
ASSEMBLY_SHA256 = "a9e0b0c8e494397363f1b90fb57034fb3119c55664c69c8681f959e3a4054064"


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Image:
    def __init__(self, path):
        self.data = Path(path).read_bytes()
        require(hashlib.sha256(self.data).hexdigest() == SEGMENT_SHA256,
                "Unexpected image hash: this audit only covers the inspected MR19.9 segment")
        require(struct.unpack_from("<I", self.data, 32)[0] == 0x41504954, "Invalid AIS magic")
        self.sections = []
        position = 36
        while position + 8 <= len(self.data):
            opcode, address = struct.unpack_from("<II", self.data, position)
            if opcode == 0x58535906:
                self.entry = address
                break
            require(opcode == 0x58535901, "Unexpected AIS command")
            size = struct.unpack_from("<I", self.data, position + 8)[0]
            start = position + 12
            require(start + size <= len(self.data), "AIS section exceeds input")
            self.sections.append((address, size, start))
            position = start + ((size + 3) & ~3)
        else:
            raise ValueError("AIS has no JUMP_CLOSE")
        require(len(self.sections) == 50 and self.entry == 0xC3493640, "Unexpected AIS layout")

    def words(self, address, count):
        for base, size, start in self.sections:
            if base <= address and address + count * 4 <= base + size:
                return struct.unpack_from("<" + "I" * count, self.data, start + address - base)
        raise ValueError("Address outside loaded sections: " + hex(address))

    def records(self, address):
        result = []
        for index in range(128):
            current = address + index * 32
            words = self.words(current, 8)
            if not any(words):
                return result
            result.append((current, words))
        raise ValueError("Unterminated descriptor list: " + hex(address))

    def record(self, address):
        return {"address": hex(address), "words": [hex(x) for x in self.words(address, 8)]}


def selected(records, value):
    matches = [(address, words) for address, words in records if words[1] == value and words[0] == 0x101]
    require(len(matches) == 1, "Conditional descriptor is not unique")
    return matches[0]


def audit(segment, assembly=None):
    image = Image(segment)
    prefix = image.words(0xC38FAD00, 3)
    require(prefix == (0x00C30005, 17, 0xC3930E00), "Unexpected CMCE prefix descriptor")
    cmce = {}
    for pdu, name, schema in [(7, "D-SETUP", 0xC38FAAA0),
                              (11, "D-TX GRANTED", 0xC38FAAF0),
                              (16, "D-FACILITY", 0xC38FAB50)]:
        pair = image.words(prefix[2] + pdu * 8, 2)
        require(pair[0] == schema, "CMCE schema mismatch")
        cmce[name] = {"pdu_type": pdu, "schema": hex(schema), "output_object": hex(pair[1])}

    # Mandatory 14-bit call identifier is an additional check on D-SETUP's identity.
    setup = image.words(0xC38FAAA0, 4)
    first = image.words(setup[3], 8)
    require(first[5:8] == (0xC38FEC40, 0, 2), "Unexpected D-SETUP first field")
    require(image.words(first[5], 3) == (0, 0x000E0002, 0), "Expected 14-bit call identifier")

    call_related = {}
    for name in ["D-SETUP", "D-TX GRANTED"]:
        wrapper = image.words(int(cmce[name]["schema"], 16), 4)
        facility = [(address, words) for address, words in image.records(wrapper[1])
                    if words[0] == 0xFFFF0103 and words[3] == 0x00030000]
        require(len(facility) == 1 and facility[0][1][5] == 0xC38FA9D0,
                "Expected call-related Facility IE 3")
        call_related[name] = image.record(facility[0][0])

    # Call-related and standalone envelopes converge on the same SS schema.
    for wrapper, child in [(0xC38FA9D0, 0xC38FA9C0), (0xC38FAB30, 0xC38FA9C0)]:
        fields = image.records(image.words(wrapper, 4)[3])
        require(len(fields) == 1 and fields[0][1][5] == child, "Unexpected Facility envelope")
    standalone = image.words(image.words(0xC38FAB50, 4)[3], 8)
    require(standalone[5] == 0xC38FAB30, "Standalone Facility does not reach expected SS wrapper")
    root = image.words(0xC38FA9C0, 4)
    require(root == (0, 0, 4, 0xC390C6D0), "Unexpected SS root")
    ss_records = image.records(root[3])
    require(ss_records[0][1][5] == 0xC38FECB8, "Unexpected SS type primitive")
    require(image.words(0xC38FECB8, 3) == (0, 0x00060001, 0), "Expected 6-bit SS type")

    tpi_address, tpi = selected(ss_records, 3)
    dgna_address, dgna = selected(ss_records, 22)
    require(tpi[5] == 0xC38FA800 and dgna[5] == 0xC38FA9B0, "Unexpected SS dispatch")
    fallback = image.words(tpi[5], 4)
    require(fallback == (0, 0, 4, 0xC3902D28), "Unexpected common fallback schema")
    fallback_records = image.records(fallback[3])
    require(fallback_records[0][1][5] == 0xC38FECC4, "Unexpected SS PDU type primitive")
    require(image.words(0xC38FECC4, 3) == (0, 0x00050001, 0), "Expected 5-bit SS PDU type")
    inform = [(address, words) for address, words in fallback_records if words[1] == 17]
    require(len(inform) == 1 and inform[0][1] == (1, 17, 0, 0xFF0000, 0, 0xC38FECDC, 4, 5),
            "Unexpected TPI INFORM fallback")

    dgna_fields = image.records(image.words(dgna[5], 4)[3])
    require(image.words(dgna_fields[0][1][5], 3) == (0, 0x00050001, 0),
            "Expected DGNA 5-bit PDU type")
    assign_address, assign = selected(dgna_fields, 7)
    deassign_address, deassign = selected(dgna_fields, 9)
    require(assign[5] == 0xC38FA980 and assign[7] == 2, "Unexpected DGNA ASSIGN schema")
    require(deassign[5] == 0xC38FA9A0 and deassign[7] == 2, "Unexpected DGNA DEASSIGN schema")

    result = {
        "scope": "Hash-bound static descriptor audit; not DSP execution or an RF test",
        "segment_sha256": SEGMENT_SHA256,
        "ais_sections": len(image.sections),
        "cmce": cmce,
        "call_related_facility_records": call_related,
        "common_ss_sequence": hex(root[3]),
        "tpi_ss_type_3": image.record(tpi_address),
        "tpi_inform_17": image.record(inform[0][0]),
        "dgna_ss_type_22": image.record(dgna_address),
        "dgna_assign_7": image.record(assign_address),
        "dgna_deassign_9": image.record(deassign_address),
        "operation_5_interpretation": "Early return with output flag=1; no body decoding in this branch",
        "conclusion": "Inspected normal CMCE/SS schema routes TPI INFORM to fallback; DGNA has body schemas",
        "limits": ["Installed MR15.2 image was not inspected",
                   "No claim about every firmware version or proprietary extension",
                   "Assembly semantics require manual review of issue packets and branch delays"],
    }
    if assembly:
        data = Path(assembly).read_bytes()
        require(hashlib.sha256(data).hexdigest() == ASSEMBLY_SHA256, "Unexpected GNU assembly hash")
        regions = [(0xC31A4AE4, 0xC31A4B50), (0xC31A8204, 0xC31A8210)]
        lines = []
        for line in data.decode("utf-8").splitlines():
            match = re.match(r"\s*([0-9a-f]+):", line)
            if match and any(lo <= int(match[1], 16) < hi for lo, hi in regions):
                lines.append(line.strip())
        result["assembly_sha256"] = ASSEMBLY_SHA256
        result["operation_5_disassembly"] = lines
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("segment", type=Path, help="Extracted segment-04-11000000.bin")
    parser.add_argument("--assembly", type=Path, help="Optional inspected dsp-main-gnu.asm")
    parser.add_argument("--output", type=Path, help="Save JSON instead of stdout")
    args = parser.parse_args()
    try:
        result = audit(args.segment, args.assembly)
    except (OSError, ValueError, struct.error) as error:
        parser.exit(1, str(error) + "\n")
    text = json.dumps(result, indent=2, ensure_ascii=True) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Pull the Parasolid body (and preview) out of a SolidWorks .sldprt — no SolidWorks needed.

  python3 -I tools/sw_partition.py PART.sldprt OUTDIR

A SolidWorks file is an OLE compound document. Its solid body is the stream
Contents/Config-0-Partition: a short header, then a zlib-deflated Parasolid
neutral-binary transmit file ("PS\\0\\0...: TRANSMIT FILE (partition)"). That file is
what xt_read.py / xt_to_step.py read. The thumbnail is the Preview stream: a 4-byte
length, then a Windows DIB. Writes NAME.x_b and NAME.preview.png; exits non-zero when
the part has no usable body (e.g. a failed import from an older CAD format, whose
partition is a ~240-byte empty transmit file).
"""

import os
import struct
import sys
import zlib

import olefile


def inflate_scan(raw):
    """The deflate data starts after a small header; find the zlib stream header."""
    for i in range(min(len(raw), 4096)):
        if raw[i] == 0x78 and i + 1 < len(raw) and raw[i + 1] in (0x01, 0x5E, 0x9C, 0xDA):
            try:
                return zlib.decompressobj().decompress(raw[i:])
            except zlib.error:
                continue
    return None


def preview_png(o, path):
    from PIL import Image
    for name in ("PreviewPNG", "Preview", "Config-0-Preview"):
        if not o.exists(name):
            continue
        raw = o.openstream(name).read()
        if raw.startswith(b"\x89PNG"):
            open(path, "wb").write(raw)
            return True
        dib = raw[4:]
        hsz, = struct.unpack("<I", dib[:4])
        bpp, = struct.unpack("<H", dib[14:16])
        ncol, = struct.unpack("<I", dib[32:36])
        pal = (ncol or (1 << bpp)) * 4 if bpp <= 8 else 0
        bmp = b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, 14 + hsz + pal) + dib
        tmp = path + ".bmp"
        open(tmp, "wb").write(bmp)
        Image.open(tmp).convert("RGB").save(path)
        os.unlink(tmp)
        return True
    return False


def main():
    src, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    name = os.path.splitext(os.path.basename(src))[0].replace(" ", "_").replace(",", "")
    o = olefile.OleFileIO(src)
    preview_png(o, os.path.join(out, name + ".preview.png"))
    if not o.exists("Contents/Config-0-Partition"):
        sys.exit(f"{src}: no Contents/Config-0-Partition stream (an assembly or drawing?)")
    xb = inflate_scan(o.openstream("Contents/Config-0-Partition").read())
    if xb is None or not xb.startswith(b"PS\x00\x00"):
        sys.exit(f"{src}: partition stream is not a Parasolid neutral-binary file")
    if len(xb) < 1000:
        sys.exit(f"{src}: partition is only {len(xb)} bytes — an empty body")
    p = os.path.join(out, name + ".x_b")
    open(p, "wb").write(xb)
    print(f"{p} ({len(xb)} bytes)")


if __name__ == "__main__":
    main()

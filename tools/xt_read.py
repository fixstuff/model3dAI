#!/usr/bin/env python3
"""Read a Parasolid neutral-binary transmit file (x_b, or a SolidWorks partition stream).

  python3 -I tools/xt_read.py FILE.bin            # summary: node counts, header
  python3 -I tools/xt_read.py FILE.bin --dump N   # print node N's fields

Implements "Parasolid XT Format Reference" (Oct 2006): neutral binary is big-endian;
node type and short ints are 2 bytes, variable lengths and ints 4, logicals/chars 1;
pointers and positive integers are index+1 in a short (a negative short means a second
short quotient follows). Files from Parasolid V14 on embed their schema as an EDIT of
base schema 13006, given the first time each node type appears — so the base layouts
(tools/xt_base_schema.json, built from the reference by xt_schema.py) plus those edits
describe every node exactly. The reader stops with the byte offset if it ever reads a
node type it cannot place: it never guesses past a desync.
"""

import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = {int(k): v for k, v in json.load(open(os.path.join(HERE, "xt_base_schema.json")))["types"].items()}
UNSET_F = -3.14158e13
TRACE = "--trace" in sys.argv
WIDTH = {"d": 4, "n": 2, "w": 2, "u": 1, "c": 1, "l": 1, "f": 8, "i": 16, "v": 24, "b": 48, "h": 24}


class XTError(Exception):
    pass


class Reader:
    def __init__(self, data):
        self.d = data
        self.o = 0

    def take(self, n):
        if self.o + n > len(self.d):
            raise XTError(f"read past end at {self.o} (+{n})")
        b = self.d[self.o:self.o + n]
        self.o += n
        return b

    def short(self):
        return struct.unpack(">h", self.take(2))[0]

    def int(self):
        return struct.unpack(">i", self.take(4))[0]

    def byte(self):
        return self.take(1)[0]

    def double(self):
        return struct.unpack(">d", self.take(8))[0]

    def ptr(self):
        """pointer index / positive integer: stored as index+1; negative = big index."""
        r = self.short()
        q = 0
        if r < 0:
            q = self.short()
            r = -r
        return q * 32767 + r - 1

    def sstring(self):
        n = self.byte()
        return self.take(n).decode("latin-1")

    def value(self, code):
        if code == "p":
            return self.ptr()
        if code == "d":
            return self.int()
        if code in ("n", "w"):
            return self.short()
        if code in ("u", "l"):
            return self.byte()
        if code == "c":
            return chr(self.byte())
        if code == "f":
            v = self.double()
            return None if v == UNSET_F else v
        if code == "i":
            return (self.double(), self.double())
        if code in ("v", "h"):
            v = (self.double(), self.double(), self.double())
            return None if v[0] == UNSET_F else v
        if code == "b":
            return tuple(self.double() for _ in range(6))
        raise XTError(f"unknown field type {code!r} at {self.o}")


def read_field_def(r):
    name = r.sstring()
    ptr_class = r.short()
    n = r.ptr()  # positive integer: 0 scalar, 1 variable, >1 array
    code = "p" if ptr_class else r.sstring()
    xmt = r.byte() if n == 1 else 1
    return {"name": name, "code": code, "n": -1 if n == 1 else n, "ptr_class": ptr_class, "xmt": xmt}


def read_schema_edit(r, ntype):
    """The schema record written before the first node of each type (V14+ files)."""
    base = BASE.get(ntype)
    if base is None or base["fields"] is None:
        nf = r.byte()
        name, desc = r.sstring(), r.sstring()
        return {"name": name, "fields": [read_field_def(r) for _ in range(nf)], "new": True}
    flag = r.byte()
    if flag == 0xFF:
        return {"name": base["name"], "fields": list(base["fields"])}
    bf = list(base["fields"])
    cur, bi = [], 0
    while True:
        if bi > len(bf):
            raise XTError(f"type {ntype} ({base['name']}): edit copies past the {len(bf)} base fields at {r.o}")
        op = chr(r.byte())
        if op == "C":
            if bi >= len(bf):
                raise XTError(f"type {ntype} ({base['name']}): edit copies base field {bi + 1} "
                              f"but the reference lists {len(bf)} at {r.o - 1}; ops so far {len(cur)}")
            cur.append(bf[bi]); bi += 1
        elif op == "D":
            bi += 1
        elif op in ("I", "A"):
            cur.append(read_field_def(r))
        elif op == "Z":
            break
        else:
            raise XTError(f"bad schema edit op {op!r} for type {ntype} at {r.o - 1}")
    if len(cur) != flag:
        raise XTError(f"type {ntype}: edit gave {len(cur)} fields, header said {flag}")
    return {"name": base["name"], "fields": cur}


def parse(data):
    r = Reader(data)
    if r.take(4) != b"PS\x00\x00":
        raise XTError("not neutral binary (no PS\\0\\0 flag)")
    version = r.take(r.short()).decode("latin-1")
    schema = r.take(r.int()).decode("latin-1")
    embedded = schema.count("_") >= 3
    max_types = r.short() if embedded else None
    usfld = r.int()
    layouts, nodes = {}, {}
    while True:
        at = r.o
        ntype = r.short()
        if ntype == 1:
            r.short()  # terminator index
            break
        if ntype not in layouts:
            if not embedded:
                layouts[ntype] = BASE[ntype]
            else:
                layouts[ntype] = read_schema_edit(r, ntype)
        lay = layouts[ntype]
        fields = lay["fields"]
        if fields is None:
            raise XTError(f"no layout for node type {ntype} at {at}")
        var = [f for f in fields if f["n"] == -1]
        nvar = r.int() if var else None
        index = r.ptr()
        vals = {}
        for f in fields:
            if f.get("xmt", 1) == 0 and f["n"] != -1:
                continue
            cnt = nvar if f["n"] == -1 else (f["n"] or None)
            if cnt is None:
                v = r.value(f["code"])
            elif f["code"] == "c":
                v = r.take(cnt).decode("latin-1")
            else:
                v = [r.value(f["code"]) for _ in range(cnt)]
            name = f["name"]
            while name in vals:  # the reference repeats a name in a few structs
                name += "_"
            vals[name] = v
        if usfld and lay["name"] not in ("POINTER_LIS_BLOCK",):
            r.take(4 * usfld)  # user field words (only on PK-visible nodes; usfld is 0 in practice)
        if index in nodes:
            raise XTError(f"duplicate node index {index} (type {ntype}) at {at}")
        nodes[index] = {"type": ntype, "name": lay["name"], "at": at, **vals}
        if TRACE:
            print(f"  @{at:6d} type {ntype:3d} {lay['name']:18s} idx {index}", file=sys.stderr)
    return {"version": version, "schema": schema, "max_types": max_types, "usfld": usfld,
            "nodes": nodes, "end": r.o, "size": len(data)}


def main():
    data = open(sys.argv[1], "rb").read()
    try:
        x = parse(data)
    except XTError as e:
        sys.exit(f"PARSE FAILED: {e}")
    from collections import Counter
    c = Counter(n["name"] for n in x["nodes"].values())
    print(f"{x['version'].strip()} | {x['schema']} | nodes {len(x['nodes'])} | read {x['end']} of {x['size']} bytes")
    print("  " + ", ".join(f"{k} {v}" for k, v in sorted(c.items(), key=lambda t: -t[1])))
    if "--dump" in sys.argv:
        print(x["nodes"][int(sys.argv[sys.argv.index("--dump") + 1])])


if __name__ == "__main__":
    main()

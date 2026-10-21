#!/usr/bin/env python3
"""Build a machine-readable Parasolid XT base schema from the XT Format Reference.

  pdftotext -layout Parasolid-XT-format-reference.pdf xt.txt
  python3 -I tools/xt_schema.py xt.txt > tools/xt_base_schema.json

Source: "Parasolid XT Format Reference", October 2006 (archived at web.archive.org,
13thmonkey.org copy). Each node is printed as a C struct whose fields carry the transmit
type in a trailing comment, e.g.  vector pvec;  // $v   — `$f[]` marks the variable-length
last field, `$f[3]` a fixed array. The "Node Types" table maps names to type numbers.
"""

import json
import re
import sys

TYPE_ROW = re.compile(r"^([A-Z][A-Z0-9_]+)\s+(\d{1,3})\s+(Yes|No)\b")
STRUCT = re.compile(r"^\s*struct\s+([A-Z][A-Z0-9_]*)_s\b(?!\s*\*)")
# the transmit code in the comment is authoritative; the semicolon is optional because the
# reference wraps some array sizes onto the next line ("actions  // $u[8]" + "[(int)...];")
FIELD = re.compile(r"\*?([A-Za-z_][A-Za-z0-9_]*)\s*(\[[^\]]*\])?\s*;?\s*//\s*\$([a-z])(\[\s*(\d*)\s*\])?")


def main():
    lines = open(sys.argv[1], encoding="utf-8", errors="replace").read().splitlines()
    types = {}
    for ln in lines:
        m = TYPE_ROW.match(ln.strip())
        if m:
            types[m.group(1)] = int(m.group(2))
    structs = {}
    i = 0
    while i < len(lines):
        m = STRUCT.match(lines[i])
        if m and "{" in "".join(lines[i:i + 8]):  # a page break can fall before the brace
            name = m.group(1)
            fields = []
            j = i + 1
            while j < len(lines) and "};" not in lines[j]:
                f = FIELD.search(lines[j])
                if f:
                    fname, _, code, arr, n = f.groups()
                    count = 0 if arr is None else (-1 if n == "" else int(n))  # -1 = variable length
                    fields.append({"name": fname, "code": code, "n": count})
                j += 1
            if fields and name not in structs:
                structs[name] = fields
            i = j
        i += 1
    # The field TABLES ("Field name  Type  Description") are more complete than the C structs
    # printed under them (BODY's table has nom_geom_state; its struct does not). Read the
    # tables too, and report every type where they disagree.
    TABLE_TYPE = {"int": "d", "pointer": "p", "pointer0": "p", "double": "f", "byte": "u", "char": "c",
                  "logical": "l", "vector": "v", "interval": "i", "box": "b", "short": "n"}
    tables, cur, in_table = {}, None, False
    for ln in lines:
        st = ln.strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]+", st) and st in types:
            cur, in_table = st, False
            continue
        if cur and st.startswith("Field name"):
            in_table = True
            tables.setdefault(cur, [])
            continue
        if in_table:
            m = re.match(r"^([a-z_][a-z0-9_]*)(\[[^\]]*\])?\s+([a-z0-9]+)\b", st)
            if m and m.group(3) in TABLE_TYPE:
                tables[cur].append((m.group(1), TABLE_TYPE[m.group(3)]))
            elif st.startswith("struct ") or st.startswith("union "):
                in_table = False
    diffs = {}
    for name, flds in structs.items():
        t = [n for n, _ in tables.get(name, [])]
        s_ = [f["name"] for f in flds]
        if t and t != s_:
            diffs[name] = {"table_only": [n for n in t if n not in s_], "struct_only": [n for n in s_ if n not in t]}
    print("table vs struct differences (report only):", json.dumps(diffs), file=sys.stderr)

    # Explicit corrections, each checked by hand against the reference's field table:
    #  BODY (p.85): the table lists nom_geom_state (byte) after body_type; the struct omits it.
    #  EDGE (p.94): the struct line "struct EDGE_s; *next_on_curve // $p" has a misplaced
    #               semicolon, so the field parser skips it; the table has it before
    #               previous_on_curve.
    def insert_after(name, after, field):
        fl = structs[name]
        k = [f["name"] for f in fl].index(after)
        if field["name"] not in [f["name"] for f in fl]:
            fl.insert(k + 1, field)
    insert_after("BODY", "body_type", {"name": "nom_geom_state", "code": "u", "n": 0})
    insert_after("EDGE", "curve", {"name": "next_on_curve", "code": "p", "n": 0})
    #  ELLIPSE (p.31): every curve/surface has sense (char) after geometric_owner; the
    #               ELLIPSE struct's line is lost in the PDF text. Verified on part B's bytes:
    #               ...geometric_owner 00 01, then 2b ('+'), then the centre vector.
    insert_after("ELLIPSE", "geometric_owner", {"name": "sense", "code": "c", "n": 0})
    schema = {}
    for name, num in sorted(types.items(), key=lambda t: t[1]):
        schema[num] = {"name": name, "fields": structs.get(name)}
    missing = [f"{v['name']}({k})" for k, v in schema.items() if v["fields"] is None]
    print(json.dumps({"source": "Parasolid XT Format Reference, Oct 2006", "types": schema}, indent=1))
    print(f"types {len(schema)}, structs {len(structs)}, types without a struct: {missing}", file=sys.stderr)


if __name__ == "__main__":
    main()

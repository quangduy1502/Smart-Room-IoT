"""Chuyen firmware/node_b_control/web/index.html -> firmware/node_b_control/include/web_page.h

Thanh vien B sua giao dien trong index.html (de xem truoc bang trinh duyet), sau do chay:
    python gateway/tools/html_to_header.py
de sinh lai web_page.h cho Thanh vien A nap vao Node B (INDEX_HTML trong PROGMEM).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "firmware" / "node_b_control" / "web" / "index.html"
DST = ROOT / "firmware" / "node_b_control" / "include" / "web_page.h"
DELIM = "rawliteral"

HEADER = """#pragma once
#include <pgmspace.h>

// Giao dien web nhung tren Node B (T07) - KHONG sua tay file nay.
// Nguon: firmware/node_b_control/web/index.html (Thanh vien B)
// Sinh lai bang: python gateway/tools/html_to_header.py
// API firmware can co: GET /api/status, POST /api/control {{"state":true|false}}
const char INDEX_HTML[] PROGMEM = R"{delim}(
{body}
){delim}";
"""


def minify(html: str) -> str:
    lines = [ln.strip() for ln in html.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--src", type=Path, default=SRC)
    p.add_argument("--dst", type=Path, default=DST)
    args = p.parse_args(argv)

    html = minify(args.src.read_text(encoding="utf-8"))
    if f"){DELIM}" in html:
        print("index.html chua chuoi ket thuc raw literal, hay doi DELIM", file=sys.stderr)
        return 1
    out = HEADER.format(delim=DELIM, body=html)
    args.dst.write_text(out, encoding="utf-8", newline="\n")
    print(f"Da ghi {args.dst} ({len(html.encode('utf-8'))} bytes HTML)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

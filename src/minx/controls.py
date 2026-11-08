"""The characters stripped from untrusted text, one set for the harness and the windows' output filter alike."""

from __future__ import annotations

import re

# C0 but \t and \n, DEL, C1 (read as CSI from UTF-8), the bidi controls (Trojan Source, CVE-2021-42574) and the line and paragraph separators, as escapes so this source cannot be reordered
CONTROL_RE = re.compile(
    "[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f"
    "\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069\\u2028\\u2029]"
)

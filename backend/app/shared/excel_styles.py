"""Presentation primitives for generated Excel reports."""

import re
from functools import cache

from openpyxl.styles import Border, Font, PatternFill, Side

BLACK = "000000"
HEADER = "E7E7E7"
NEUTRAL = "F0F0F0"
BORDER = "D9D9D9"
ERROR = "F4CCCC"
WARNING = "FFF2CC"
SUCCESS = "D9EAD3"
COLOR_DIRECTIVE = re.compile(
    r'"[^"]*"|\\.|(\[(?:Black|Blue|Cyan|Green|Magenta|Red|White|Yellow|Color\d+)\])', re.IGNORECASE
)

_EDGE = Side(style="thin", color=f"FF{BORDER}")
_LIGHT_BORDER = Border(left=_EDGE, right=_EDGE, top=_EDGE, bottom=_EDGE)


@cache
def text_font(size=11, *, bold=False):
    return Font(name="Calibri", size=size, bold=bold, color=f"FF{BLACK}")


@cache
def solid_fill(color):
    return PatternFill("solid", fgColor=f"FF{color}")


@cache
def conditional_fill(color):
    # Excel renders a differential fill from bgColor, unlike ordinary cell fills.
    return PatternFill(bgColor=f"FF{color}")


def mark(cell, color):
    cell.fill = solid_fill(color)
    cell.border = _LIGHT_BORDER


def heading(cell, size=11):
    cell.font = text_font(size, bold=True)
    mark(cell, HEADER)


def plain_number_format(value):
    return COLOR_DIRECTIVE.sub(lambda match: "" if match[1] else match[0], value)

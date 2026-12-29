"""Small, filterable Excel exports with explicit types for untrusted text."""

from datetime import date
from decimal import Decimal
from io import BytesIO
import re

import xlsxwriter


def workbook(title, headings, rows) -> bytes:
    """Write a table from an iterable of rows. Only typed values become numeric."""
    headings = tuple(headings)
    if not headings or len(headings) > 16_384:
        raise ValueError("The export exceeds Excel's column limits.")
    output = BytesIO()
    options = {
        "in_memory": True, "strings_to_formulas": False,
        "strings_to_urls": False, "strings_to_numbers": False,
    }
    with xlsxwriter.Workbook(output, options) as book:
        name = re.sub(r"[\[\]:*?/\\]", "-", title)[:31].strip("'") or "Export"
        sheet = book.add_worksheet(name)
        book.set_properties({"title": title})
        sheet.set_tab_color("#086353")
        sheet.hide_gridlines(2)
        sheet.freeze_panes(1, 0)
        sheet.set_landscape()
        sheet.set_paper(9)  # A4
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(0)
        header = book.add_format({
            "bold": True, "font_color": "#FFFFFF", "bg_color": "#086353",
            "align": "left", "valign": "vcenter", "indent": 1,
        })
        sheet.set_row(0, 29)
        widths = []
        for col, label in enumerate(headings):
            sheet.write_string(0, col, label, header)
            widths.append(max(14, len(label) + 7))

        # Reuse formats across rows so a large export still has a small style table.
        bands = []
        for fill in ("#FFFFFF", "#EFF6F3"):
            base = {"font_color": "#162F32", "bg_color": fill, "valign": "vcenter", "indent": 1}
            bands.append({
                "text": book.add_format({**base, "num_format": "@", "text_wrap": True}),
                "amount": book.add_format({**base, "num_format": "#,##0.00##", "align": "right"}),
                "integer": book.add_format({**base, "num_format": "0", "align": "right"}),
                "date": book.add_format({**base, "num_format": "yyyy-mm-dd", "align": "left"}),
            })
        last = 0
        for last, row in enumerate(rows, start=1):
            if last >= 1_048_576:
                raise ValueError("The export exceeds Excel's row limit. Choose a smaller range.")
            band = bands[(last - 1) % 2]
            for col, (value, _) in enumerate(zip(row, headings, strict=True)):
                if value is None or value == "":
                    sheet.write_blank(last, col, None, band["text"])
                elif isinstance(value, Decimal):
                    sheet.write_number(last, col, value, band["amount"])
                    widths[col] = max(widths[col], len(f"{value:,.4f}") + 4)
                elif type(value) is int:
                    sheet.write_number(last, col, value, band["integer"])
                elif isinstance(value, date):
                    sheet.write_datetime(last, col, value, band["date"])
                else:
                    # Preserve phone prefixes, leading zeros and formula-like values verbatim.
                    value = str(value)
                    if sheet.write_string(last, col, value, band["text"]) != 0:
                        raise ValueError("A text field exceeds Excel's cell length limit.")
                    widths[col] = max(widths[col], max(map(len, value.splitlines()), default=0) + 5)
        for col, width in enumerate(widths):
            sheet.set_column(col, col, min(52, width))
        sheet.autofilter(0, 0, last, len(headings) - 1)
    return output.getvalue()

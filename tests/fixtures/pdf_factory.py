"""Test helpers and ReportLab PDF generators matching real back-office reports."""

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle


def build_sales_and_labor_pdf() -> bytes:
    """Generate a realistic borderless 'Sales and Labor Report by Hour' PDF (daytime rows)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    # Top header
    c.setFont("Helvetica-Bold", 11)
    c.drawString(30, height - 35, "Sales and Labor Report by Hour")
    c.drawRightString(width - 30, height - 35, "All DQ Locations")

    c.setFont("Helvetica", 8.5)
    c.drawString(30, height - 50, "11/24/2026 2:15:04 PM (UTC-05:00) Eastern Time (US & Canada)")
    c.drawRightString(width - 30, height - 50, "Tuesday, November 24, 2026")

    c.setStrokeColor(colors.black)
    c.line(25, height - 60, width - 25, height - 60)

    cols_x = [30, 125, 185, 255, 320, 390, 455, 515, 575]
    headers = [
        "Hour",
        "Net Sales",
        "Guests",
        "Guest Average",
        "Orders",
        "Order Average",
        "Labor Hours",
        "Labor Dollars",
        "Labor Percent",
    ]

    y = height - 76
    c.setFont("Helvetica-Bold", 8)
    for x, h in zip(cols_x, headers):
        if x == 30:
            c.drawString(x, y, h)
        else:
            c.drawRightString(x, y, h)

    rows = [
        ("9:00 AM", "$0.00", "0", "$0.00", "0", "$0.00", "1.68", "$24.90", "100.00%"),
        ("10:00 AM", "$131.27", "9", "$14.59", "9", "$14.59", "7.25", "$102.72", "78.25%"),
        ("11:00 AM", "$847.71", "63", "$13.46", "63", "$13.46", "11.35", "$139.95", "16.51%"),
        ("12:00 PM", "$1,572.09", "128", "$12.28", "128", "$12.28", "19.08", "$232.30", "14.78%"),
        ("1:00 PM", "$962.86", "81", "$11.89", "81", "$11.89", "18.05", "$222.93", "23.15%"),
        ("2:00 PM", "$240.19", "20", "$12.01", "20", "$12.01", "3.80", "$47.86", "19.93%"),
    ]

    c.setFont("Helvetica", 8)
    y -= 14
    for row in rows:
        for x, val in zip(cols_x, row):
            if x == 30:
                c.drawString(x, y, val)
            else:
                c.drawRightString(x, y, val)
        y -= 13

    c.setFont("Helvetica-Bold", 8.5)
    total_row = ("Total", "$3,754.12", "301", "$12.47", "301", "$12.47", "61.22", "$770.67", "20.53%")
    for x, val in zip(cols_x, total_row):
        if x == 30:
            c.drawString(x, y, val)
        else:
            c.drawRightString(x, y, val)

    c.setFont("Helvetica", 8)
    c.drawRightString(width - 30, 25, "Page 1 of 1")
    c.showPage()
    c.save()
    return buf.getvalue()


def build_kitchen_speed_pdf() -> bytes:
    """Generate a realistic borderless Elijay/Metter 'Kitchen Speed of Service by Hour' PDF."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(letter))
    width, height = landscape(letter)

    c.setFont("Helvetica-Bold", 11)
    c.drawString(25, height - 35, "Kitchen Speed of Service by Hour")
    c.drawCentredString(width * 0.52, height - 35, "10912 - Ellijay, GA - GC-B")

    c.setFont("Helvetica", 8.5)
    c.drawString(25, height - 50, "11/24/2026 1:34:43 PM (UTC-05:00) Eastern Time (US & Canada)")
    c.drawCentredString(width * 0.52, height - 50, "Tuesday, November 24, 2026")

    cols_x = [105, 145, 185, 225, 265, 310, 365, 415, 460, 505, 560, 605, 650, 695, 740, 780]
    headers_line1 = [
        "Hour",
        "DT Chill",
        "DT Hot",
        "DT Expo",
        "FC Hot",
        "FC Chill",
        "FC/DT Fryer",
        "FC/DT OJ",
        "Spare",
        "FC Expo",
        "Menu Item",
        "Spare 1",
        "Spare 2",
        "Spare 3",
        "Spare 4",
        "Average",
    ]
    headers_line2 = {
        8: "Queue",
        10: "Header",
    }

    y = height - 80
    c.setFont("Helvetica-Bold", 7)
    for idx, (x, h) in enumerate(zip(cols_x, headers_line1)):
        c.drawRightString(x, y, h)
        if idx in headers_line2:
            c.drawRightString(x, y - 9, headers_line2[idx])

    rows = [
        ("10:00 AM - 10:59 AM", "1:02:25", "0:00", "12:41", "37:39", "0:00", "43:23", "0:00", "0:00", "14:07", "0:00", "0:00", "0:00", "0:00", "0:00", "34:03"),
        ("11:00 AM - 11:59 AM", "27:20", "6:03", "4:44", "10:07", "33:53", "9:14", "0:00", "0:00", "5:47", "0:00", "0:00", "0:00", "0:00", "0:00", "10:00"),
        ("12:00 PM - 12:59 PM", "3:30", "5:07", "5:00", "7:29", "9:33", "3:30", "0:00", "0:00", "8:37", "0:00", "0:00", "0:00", "0:00", "0:00", "5:36"),
        ("1:00 PM - 1:59 PM", "3:23", "4:43", "8:21", "11:07", "1:57", "2:57", "0:00", "0:00", "5:39", "0:00", "0:00", "0:00", "0:00", "0:00", "5:13"),
    ]

    c.setFont("Helvetica", 7.5)
    y -= 22
    for row in rows:
        for x, val in zip(cols_x, row):
            c.drawRightString(x, y, val)
        y -= 13

    c.setFont("Helvetica-Bold", 7.5)
    avg_row = ("Average", "14:13", "5:15", "5:39", "9:51", "14:48", "5:41", "0:00", "0:00", "7:34", "0:00", "0:00", "0:00", "0:00", "0:00", "")
    for x, val in zip(cols_x, avg_row):
        if val:
            c.drawRightString(x, y, val)

    c.showPage()
    c.save()
    return buf.getvalue()


def build_jasper_kitchen_speed_pdf() -> bytes:
    """Generate a realistic Jasper (#13129) 'Kitchen Speed of Service by Hour' PDF with DT Expeditor."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=landscape(letter))
    width, height = landscape(letter)

    c.setFont("Helvetica-Bold", 11)
    c.drawString(20, height - 35, "Kitchen Speed of Service by Hour")
    c.drawCentredString(width * 0.52, height - 35, "13129 - Jasper, GA - GC")

    c.setFont("Helvetica", 8.5)
    c.drawString(20, height - 50, "12/22/2026 10:05:18 PM (UTC-05:00) Eastern Time (US & Canada)")
    c.drawCentredString(width * 0.52, height - 50, "Tuesday, December 22, 2026")

    cols_x = [95, 138, 182, 226, 275, 326, 372, 412, 456, 502, 558, 602, 642, 680, 718, 752, 784]
    headers_line1 = [
        "Hour",
        "Blizzard",
        "Burger",
        "DT Expo",
        "Sandwich/Other",
        "Other Treats/Chill",
        "Fryer",
        "Spare",
        "Spare",
        "DT Expeditor",
        "Menu Item Header",
        "Popcorn",
        "Spare 1",
        "Spare 2",
        "Spare 3",
        "Spare 4",
        "Average",
    ]
    headers_line2 = {
        1: "Station",
        2: "Station",
        3: "Window",
        4: "Station",
        5: "Station",
        6: "Station",
        8: "Queue",
    }

    y = height - 80
    c.setFont("Helvetica-Bold", 6.2)
    for idx, (x, h) in enumerate(zip(cols_x, headers_line1)):
        c.drawRightString(x, y, h)
        if idx in headers_line2:
            c.drawRightString(x, y - 8, headers_line2[idx])

    rows = [
        ("10:00 AM - 10:59 AM", "16:25", "36:50", "3:28", "0:00", "53:15", "17:51", "2:19", "0:00", "0:47", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "18:42"),
        ("11:00 AM - 11:59 AM", "4:54", "13:47", "3:22", "10:55", "24:30", "9:21", "47:46", "0:00", "7:19", "0:00", "0:00", "19:09", "0:00", "0:00", "0:00", "10:49"),
        ("12:00 PM - 12:59 PM", "7:52", "8:14", "5:04", "9:46", "14:02", "5:26", "10:39", "0:00", "3:54", "0:00", "0:00", "12:55", "0:00", "0:00", "0:00", "7:17"),
        ("1:00 PM - 1:59 PM", "6:19", "17:51", "3:01", "19:04", "6:42", "10:28", "7:15", "0:00", "3:18", "0:00", "0:00", "15:57", "0:00", "0:00", "0:00", "8:47"),
        ("2:00 PM - 2:59 PM", "4:44", "15:17", "4:43", "28:37", "3:49", "7:58", "9:03", "0:00", "7:32", "0:00", "0:00", "9:22", "0:00", "0:00", "0:00", "8:42"),
        ("3:00 PM - 3:59 PM", "4:19", "33:22", "2:23", "17:23", "6:45", "11:56", "9:42", "0:00", "2:47", "0:00", "0:00", "9:15", "0:00", "0:00", "0:00", "9:58"),
        ("4:00 PM - 4:59 PM", "2:18", "5:22", "2:14", "16:18", "6:00", "6:34", "1:47", "0:00", "2:57", "0:00", "0:00", "5:40", "0:00", "0:00", "0:00", "4:46"),
        ("5:00 PM - 5:59 PM", "2:50", "8:55", "3:27", "11:54", "9:40", "7:27", "11:33", "0:00", "1:42", "0:00", "0:00", "32:47", "0:00", "0:00", "0:00", "7:13"),
        ("6:00 PM - 6:59 PM", "7:12", "6:14", "3:13", "19:48", "8:57", "7:36", "15:57", "0:00", "2:20", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "6:21"),
        ("7:00 PM - 7:59 PM", "3:21", "15:50", "4:10", "34:37", "9:23", "16:56", "32:12", "0:00", "2:38", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "11:36"),
        ("8:00 PM - 8:59 PM", "3:11", "15:01", "2:24", "1:03:44", "2:23", "21:22", "5:21", "0:00", "0:42", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "8:20"),
        ("9:00 PM - 9:59 PM", "2:35", "0:00", "7:18", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "0:00", "5:32"),
    ]

    c.setFont("Helvetica", 6.5)
    y -= 20
    for row in rows:
        for x, val in zip(cols_x, row):
            c.drawRightString(x, y, val)
        y -= 12

    c.setFont("Helvetica-Bold", 6.5)
    avg_row = ("Average", "4:58", "13:07", "3:35", "17:50", "9:47", "9:13", "13:35", "0:00", "3:36", "0:00", "0:00", "15:48", "0:00", "0:00", "0:00", "")
    for x, val in zip(cols_x, avg_row):
        if val:
            c.drawRightString(x, y, val)

    c.showPage()
    c.save()
    return buf.getvalue()


def build_ellijay_sales_labor_full_day_pdf() -> bytes:
    """Generate full-day Ellijay (#10912) 'Sales and Labor Report by Hour' matching Image 3."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    c.setFont("Helvetica-Bold", 11)
    c.drawString(30, height - 35, "Sales and Labor Report by Hour")
    c.drawRightString(width - 30, height - 35, "10912 - Ellijay, GA - GC-B")

    c.setFont("Helvetica", 8.5)
    c.drawString(30, height - 50, "12/22/2026 10:05:46 PM (UTC-05:00) Eastern Time (US & Canada)")
    c.drawRightString(width - 30, height - 50, "Tuesday, December 22, 2026")

    c.line(25, height - 60, width - 25, height - 60)

    cols_x = [30, 125, 185, 255, 320, 390, 455, 515, 575]
    headers = [
        "Hour",
        "Net Sales",
        "Guests",
        "Guest Average",
        "Orders",
        "Order Average",
        "Labor Hours",
        "Labor Dollars",
        "Labor Percent",
    ]

    y = height - 76
    c.setFont("Helvetica-Bold", 8)
    for x, h in zip(cols_x, headers):
        if x == 30:
            c.drawString(x, y, h)
        else:
            c.drawRightString(x, y, h)

    rows = [
        ("9:00 AM", "$0.00", "0", "$0.00", "0", "$0.00", "0.52", "$9.18", "100.00%"),
        ("10:00 AM", "$37.63", "4", "$9.41", "4", "$9.41", "2.00", "$33.93", "90.17%"),
        ("11:00 AM", "$220.22", "18", "$12.23", "18", "$12.23", "3.40", "$52.35", "23.77%"),
        ("12:00 PM", "$419.04", "33", "$12.70", "33", "$12.70", "5.50", "$70.45", "16.81%"),
        ("1:00 PM", "$539.77", "50", "$10.80", "50", "$10.80", "4.95", "$64.24", "11.90%"),
        ("2:00 PM", "$528.44", "39", "$13.55", "39", "$13.55", "5.18", "$70.46", "13.33%"),
        ("3:00 PM", "$392.83", "30", "$13.09", "30", "$13.09", "4.58", "$71.04", "18.08%"),
        ("4:00 PM", "$412.24", "32", "$12.88", "32", "$12.88", "5.47", "$68.74", "16.67%"),
        ("5:00 PM", "$369.93", "23", "$16.08", "23", "$16.08", "5.22", "$68.51", "18.52%"),
        ("6:00 PM", "$545.13", "33", "$16.52", "33", "$16.52", "5.35", "$76.83", "14.09%"),
        ("7:00 PM", "$544.06", "51", "$10.67", "51", "$10.67", "5.37", "$73.61", "13.53%"),
        ("8:00 PM", "$197.20", "15", "$13.15", "15", "$13.15", "5.50", "$72.46", "36.74%"),
        ("9:00 PM", "$99.38", "5", "$19.88", "5", "$19.88", "4.98", "$64.41", "64.81%"),
        ("10:00 PM", "$0.00", "0", "$0.00", "0", "$0.00", "0.25", "$4.22", "100.00%"),
    ]

    c.setFont("Helvetica", 8)
    y -= 14
    for row in rows:
        for x, val in zip(cols_x, row):
            if x == 30:
                c.drawString(x, y, val)
            else:
                c.drawRightString(x, y, val)
        y -= 13

    c.setFont("Helvetica-Bold", 8.5)
    total_row = ("Total", "$4,305.87", "333", "$12.93", "333", "$12.93", "58.27", "$800.43", "18.59%")
    for x, val in zip(cols_x, total_row):
        if x == 30:
            c.drawString(x, y, val)
        else:
            c.drawRightString(x, y, val)

    c.showPage()
    c.save()
    return buf.getvalue()


def build_hme_zoom_day_report_pdf(store_code: str = "10912") -> bytes:
    """Generate bordered HME ZOOM Nitro 'Day Report' PDF matching Image 1."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    # Header banner
    c.setFillColor(colors.HexColor("#2c344a"))
    c.rect(30, height - 105, width - 60, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(width / 2, height - 48, "Day Report")
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(40, height - 68, f"Store: #{store_code}")
    c.drawRightString(width - 40, height - 68, "Print Date: 12/22/2026 9:30:01 PM")
    c.drawString(40, height - 88, "Date Range: 12/22/2026 10:30:00 AM to 12/22/2026 9:29:59 PM")

    # Summary Table
    summary_data = [
        ["Event", "Total Cars", "Avg Time (mm:ss)", "Top 3 Longest Times", "Duration (mm:ss)"],
        ["Menu Board", "220", "00:44", "12/22/2026 2:20:46 PM", "02:36"],
        ["Greet", "220", "00:03", "12/22/2026 1:37:49 PM", "00:25"],
        ["Window 1", "220", "01:28", "12/22/2026 8:34:52 PM", "04:05"],
        ["Avg Queue Time 1", "220", "01:02", "12/22/2026 4:06:12 PM", "03:29"],
        ["Lane Total", "220", "03:15", "12/22/2026 7:50:17 PM", "05:07"],
        ["Lane Total 2", "220", "02:30", "12/22/2026 8:34:52 PM", "04:18"],
    ]
    t1 = Table(summary_data, colWidths=[105, 65, 85, 160, 95])
    t1.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3d2a2")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ]
        )
    )
    t1.wrapOn(c, width, height)
    t1.drawOn(c, 30, height - 270)

    # Goal Statistics Table
    goal_data = [
        ["Goal Statistics", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
        ["", "Cars < Goal A", "", "", "Cars < Goal B", "", "", "Cars < Goal C", "", "", "Cars < Goal D", "", "", "Cars >= Goal D", "", ""],
        ["Event", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%"],
        ["Menu Board", "00:35", "97", "44%", "00:45", "32", "15%", "01:00", "38", "17%", "01:15", "22", "10%", "01:15", "31", "14%"],
        ["Greet", "00:05", "186", "85%", "00:10", "26", "12%", "00:15", "6", "3%", "00:20", "0", "0%", "00:20", "2", "0%"],
        ["Window 1", "03:00", "211", "96%", "03:30", "6", "3%", "04:30", "3", "1%", "05:30", "0", "0%", "05:30", "0", "0%"],
        ["Lane Total", "A", "54", "25%", "B", "51", "23%", "C", "33", "15%", "04:30", "74", "34%", "04:30", "8", "3%"],
        ["Lane Total 2", "00:00", "0", "0%", "00:00", "0", "0%", "00:00", "0", "0%", "00:00", "0", "0%", "00:00", "220", "100%"],
    ]
    col_w = [66] + [35, 28, 26] * 5
    t2 = Table(goal_data, colWidths=col_w)
    t2.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("SPAN", (0, 0), (15, 0)),
                ("SPAN", (1, 1), (3, 1)),
                ("SPAN", (4, 1), (6, 1)),
                ("SPAN", (7, 1), (9, 1)),
                ("SPAN", (10, 1), (12, 1)),
                ("SPAN", (13, 1), (15, 1)),
                ("BACKGROUND", (0, 0), (-1, 2), colors.HexColor("#f3d2a2")),
                ("FONTNAME", (0, 0), (-1, 2), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 6.2),
                ("ALIGN", (0, 0), (-1, 1), "CENTER"),
            ]
        )
    )
    t2.wrapOn(c, width, height)
    t2.drawOn(c, 30, height - 430)

    c.showPage()
    c.save()
    return buf.getvalue()


def build_hme_zoom_metter_daypart_pdf(store_code: str = "43246") -> bytes:
    """Generate HME 'Daypart Summary Report' where 04:30 sits in 'Cars < Goal B' (6 cars, 11%)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    c.setFillColor(colors.HexColor("#2c344a"))
    c.rect(30, height - 105, width - 60, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(width / 2, height - 48, "Daypart Summary Report")
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(40, height - 68, f"Restaurant #{store_code} DQ Metter")
    c.drawRightString(width - 40, height - 68, "Print Date 12/23/2026 9:35:04 PM")
    c.drawString(40, height - 88, "Date 12/23/2026 4:01:00 PM to 12/23/2026 9:34:59 PM")

    summary_data = [
        ["Event", "Total Cars", "Avg Time (mm:ss)", "Top 3 Longest Times", "Duration (mm:ss)"],
        ["Menu", "52", "00:49", "12/23/2026 6:29:48 PM", "02:25"],
        ["Greet", "52", "00:05", "12/23/2026 4:47:03 PM", "00:29"],
        ["Service", "54", "01:29", "12/23/2026 6:52:58 PM", "03:16"],
        ["Lane Total", "54", "02:40", "12/23/2026 6:52:58 PM", "05:34"],
        ["Lane Total 2", "54", "02:40", "12/23/2026 6:52:58 PM", "05:34"],
        ["Avg Queue Time", "52", "00:24", "12/23/2026 7:25:54 PM", "03:36"],
    ]
    t1 = Table(summary_data, colWidths=[105, 65, 85, 160, 95])
    t1.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3d2a2")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ]
        )
    )
    t1.wrapOn(c, width, height)
    t1.drawOn(c, 30, height - 270)

    goal_data = [
        ["Goal Statistics", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""],
        ["", "Cars < Goal A", "", "", "Cars < Goal B", "", "", "Cars < Goal C", "", "", "Cars < Goal D", "", "", "Cars >= Goal D", "", ""],
        ["Event", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%", "Goal (mm:ss)", "Cars", "%"],
        ["Menu", "00:30", "17", "33%", "00:40", "8", "15%", "00:50", "7", "13%", "01:00", "4", "8%", "01:00", "16", "31%"],
        ["Greet", "00:05", "28", "54%", "00:10", "17", "33%", "00:15", "4", "8%", "00:20", "1", "2%", "00:20", "2", "4%"],
        ["Service", "02:25", "48", "89%", "03:40", "6", "11%", "05:05", "0", "0%", "06:40", "0", "0%", "06:40", "0", "0%"],
        ["Lane Total", "03:30", "45", "83%", "04:30", "6", "11%", "06:00", "3", "6%", "08:00", "0", "0%", "08:00", "0", "0%"],
        ["Lane Total 2", "03:30", "45", "83%", "04:30", "6", "11%", "06:00", "3", "6%", "08:00", "0", "0%", "08:00", "0", "0%"],
    ]
    col_w = [66] + [35, 28, 26] * 5
    t2 = Table(goal_data, colWidths=col_w)
    t2.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("SPAN", (0, 0), (15, 0)),
                ("SPAN", (1, 1), (3, 1)),
                ("SPAN", (4, 1), (6, 1)),
                ("SPAN", (7, 1), (9, 1)),
                ("SPAN", (10, 1), (12, 1)),
                ("SPAN", (13, 1), (15, 1)),
                ("BACKGROUND", (0, 0), (-1, 2), colors.HexColor("#f3d2a2")),
                ("FONTNAME", (0, 0), (-1, 2), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 6.2),
                ("ALIGN", (0, 0), (-1, 1), "CENTER"),
            ]
        )
    )
    t2.wrapOn(c, width, height)
    t2.drawOn(c, 30, height - 430)

    c.showPage()
    c.save()
    return buf.getvalue()

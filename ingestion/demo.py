"""Reproducible synthetic workbook. No production inputs."""

from openpyxl import Workbook

from .reader import SCHEMA


def generate(path):
    data = {
        "Holdings": [
            ["F01", "001", "ILS", "10", "100", "10", "Alpha", "Synthetic A"],
            ["F01", "002", "ILS", "20", "200", "20", "Alpha", "Synthetic B"],
            ["F01", "003", "ILS", "70", "700", "70", "Alpha", "Synthetic C"],
            ["F02", "001", "ILS", "12", "120", "12", "Beta", "Synthetic A"],
            ["F02", "004", "ILS", "80", "800", "80", "Beta", "Synthetic D"],
            [
                "F02",
                "005",
                "USD",
                "1",
                "12.345678901234567890123456789012345",
                "1.23",
                "Beta",
                "Synthetic E",
                "3.2",
            ],
        ],
        "Equities": [["001", "Synthetic A", "10000", "0", "1000", "2", "10", "Demo"]],
        "Bonds": [
            [
                "002",
                "Synthetic B",
                "8000",
                "0.5",
                "1.2",
                "4",
                "3",
                "fixed",
                "none",
                None,
            ]
        ],
        "Government": [
            ["003", "Synthetic C", "none", "5", "2", "0.2", "3000"],
            ["004", "Synthetic D", "CPI", "6", "2.5", "0.3", "4000"],
        ],
        "Bank": [["F01", "10", "0", "90"], ["F02", "13", "1", "80"]],
    }
    book = Workbook()
    book.remove(book.active)
    for name, rows in data.items():
        sheet = book.create_sheet(name)
        sheet.append(SCHEMA["columns"][name])
        for row in rows:
            sheet.append(["2026-12-16", *row])
        if name == "Holdings":
            sheet.append(SCHEMA["columns"][name])
    book.save(path)

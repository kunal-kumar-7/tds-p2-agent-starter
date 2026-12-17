import unittest

from ga6_chart import build_report


class ChartReportTest(unittest.TestCase):
    def setUp(self):
        self.observations = {
            "assignment": "DEMO-CHART",
            "date_codes": ["D01", "D02", "D03"],
            "points": [
                {"date": "D03", "revenue": 67890},
                {"date": "D01", "revenue": "$12,345.00"},
                {"date": "D02", "revenue": "−$42"},
            ],
        }

    def test_normalizes_exact_tooltips_and_preserves_chart_date_order(self):
        report = build_report(self.observations)
        self.assertEqual(report, {
            "assignment": "DEMO-CHART",
            "values": {"D01": 12345, "D02": -42, "D03": 67890},
        })
        self.assertEqual(list(report["values"]), ["D01", "D02", "D03"])

    def test_rejects_inexact_and_malformed_revenues(self):
        for value in ("$3,4", "12.25", "1.2k", "$12.0001", 12.0, True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "whole-dollar"):
                self.observations["points"][0]["revenue"] = value
                build_report(self.observations)

    def test_rejects_missing_point(self):
        self.observations["points"].pop()
        with self.assertRaisesRegex(ValueError, "missing"):
            build_report(self.observations)

    def test_rejects_duplicate_and_unexpected_dates(self):
        for date in ("D01", "D04"):
            with self.subTest(date=date), self.assertRaisesRegex(ValueError, "expected and unique"):
                self.observations["points"][0]["date"] = date
                build_report(self.observations)

    def test_rejects_duplicate_expected_dates(self):
        self.observations["date_codes"].append("D01")
        with self.assertRaisesRegex(ValueError, "must be unique"):
            build_report(self.observations)

    def test_rejects_non_chart_fields(self):
        self.observations["assignment"] = "student@example.test"
        with self.assertRaisesRegex(ValueError, "must be a chart code"):
            build_report(self.observations)
        self.observations["assignment"] = "DEMO-CHART"
        self.observations["link"] = "https://example.test"
        with self.assertRaisesRegex(ValueError, "must contain"):
            build_report(self.observations)


if __name__ == "__main__":
    unittest.main()

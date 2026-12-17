"""Build a GA6 report from dates and exact values read from the chart UI.

Input JSON contains the displayed assignment ID, all expected date codes,
and the independently observed date/revenue pairs. For example:

    {"assignment":"DEMO-CHART","date_codes":["D01","D02"],
     "points":[{"date":"D01","revenue":"$12,345"},
               {"date":"D02","revenue":67890}]}

Run `python ga6_chart.py chart-observations.json` and save the output as
`report.json`. The input and output contain chart data only.
"""

import argparse
import json
import re
from pathlib import Path


CHART_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
REVENUE = re.compile(r"(?P<sign>-?)(?:\$\s*)?(?P<dollars>[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.00)?")


def chart_code(value, label):
    if not isinstance(value, str) or not CHART_CODE.fullmatch(value):
        raise ValueError(f"{label} must be a chart code.")
    return value


def whole_dollars(value):
    if type(value) is int:
        return value
    if isinstance(value, str):
        match = REVENUE.fullmatch(value.strip().replace("−", "-"))
        if match:
            return int(match["sign"] + match["dollars"].replace(",", ""))
    raise ValueError("Each revenue must be an exact whole-dollar amount.")


def build_report(observations):
    if not isinstance(observations, dict) or set(observations) != {"assignment", "date_codes", "points"}:
        raise ValueError("Input must contain assignment, date_codes and points.")
    assignment = chart_code(observations["assignment"], "Assignment")

    date_codes = observations["date_codes"]
    points = observations["points"]
    if not isinstance(date_codes, list) or not date_codes or not isinstance(points, list):
        raise ValueError("Input must list expected date codes and observed points.")
    expected_dates = {chart_code(date, "Date") for date in date_codes}
    if len(expected_dates) != len(date_codes):
        raise ValueError("Expected date codes must be unique.")

    values = {}
    for point in points:
        if not isinstance(point, dict) or set(point) != {"date", "revenue"}:
            raise ValueError("Each point must contain a date and revenue.")
        date = chart_code(point["date"], "Date")
        if date not in expected_dates or date in values:
            raise ValueError("Observed dates must be expected and unique.")
        values[date] = whole_dollars(point["revenue"])
    if set(values) != expected_dates:
        raise ValueError("An expected date is missing an exact revenue.")

    return {
        "assignment": assignment,
        "values": {date: values[date] for date in date_codes},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path, help="JSON file containing data read from the chart")
    args = parser.parse_args()
    try:
        observations = json.loads(args.observations.read_text(encoding="utf-8"))
        report = build_report(observations)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Could not build GA6 report: {error}\n")

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

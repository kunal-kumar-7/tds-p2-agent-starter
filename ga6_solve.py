"""Opt-in GA6 chart workflow using visible first-party browser controls."""

from contextlib import contextmanager
from hashlib import sha256
import re
from urllib.parse import urlsplit

from ga6_chart import build_report


EXAM_ORIGIN = "https://exam.sanand.workers.dev"
EXAM_PATH = "/tds-2026-09-ga6"
CHART_PATH = "/questionData"
CHART_LOCATION = {"origin": EXAM_ORIGIN, "path": CHART_PATH}
QUESTION = "#hq-night-chart-server"
CHART_LINK = "Open your chart"
REPORT_FIELD = "GitHub report permalink"
DATE_PATTERN = r"D\d{1,4}"
ID_LINE = re.compile(
    r"^(?:Assignment(?: ID)?|Chart ID)[ \t]*:[ \t]*([^\s·]+)(?:[ \t]*·[ \t]*Deadline:[^\n]*)?[ \t]*$",
    re.I | re.M,
)
DATE_LINE = re.compile(r"^(?:Expected )?Date codes\s*:[ \t]*(.+)$", re.I | re.M)
FULL_CHART_SCORE = re.compile(r"\bBest score:\s*1(?:\.0+)?(?![\d.])", re.I)
PERMALINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/blob/[0-9a-f]{40}/report\.json", re.ASCII)
DIGIT_GLYPHS = {glyph: str(digit) for digit, glyph in enumerate((
    "01110/10001/10011/10101/11001/10001/01110",
    "00100/01100/00100/00100/00100/00100/01110",
    "01110/10001/00001/00010/00100/01000/11111",
    "11110/00001/00001/01110/00001/00001/11110",
    "00010/00110/01010/10010/11111/00010/00010",
    "11111/10000/10000/11110/00001/00001/11110",
    "01110/10000/10000/11110/10001/10001/01110",
    "11111/00001/00010/00100/01000/01000/01000",
    "01110/10001/10001/01110/10001/10001/01110",
    "01110/10001/10001/01111/00001/00001/01110",
))}


class NeedsInput(Exception):
    """A required visible signal was missing or ambiguous."""


class GraderUnavailable(Exception):
    """The course server explicitly rejected the request before grading."""


def chart_labels(body, axis_labels):
    assignments = set(ID_LINE.findall(body))
    if len(assignments) != 1:
        raise NeedsInput("A single chart assignment ID was not visible.")

    explicit = DATE_LINE.findall(body)
    if len(explicit) > 1:
        raise NeedsInput("More than one date-code schedule was visible.")
    if explicit:
        dates = re.split(r"[,\s]+", explicit[0].strip())
        if not all(re.fullmatch(DATE_PATTERN, date) for date in dates):
            raise NeedsInput("The visible date-code schedule could not be read exactly.")
    else:
        dates = [value.strip() for value in axis_labels if re.fullmatch(DATE_PATTERN, value.strip())]
    if not dates or len(dates) != len(set(dates)):
        raise NeedsInput("A complete, unambiguous set of date labels was not visible.")
    return next(iter(assignments)), dates


def visible_one(locator, reason):
    if locator.count() != 1 or not locator.is_visible():
        raise NeedsInput(reason)
    return locator


def table_points(chart):
    candidates = []
    for table in chart.get_by_role("table").all():
        if not table.is_visible():
            continue
        headings = [label.strip().casefold() for label in table.get_by_role("columnheader").all_inner_texts()]
        if len(headings) != 2 or headings[0] not in {"date", "date code"} or headings[1] not in {"revenue", "exact revenue"}:
            continue
        points = []
        for row in table.get_by_role("row").all():
            cells = row.get_by_role("cell").all_inner_texts()
            if cells:
                if len(cells) != 2:
                    raise NeedsInput("The visible revenue table has ambiguous rows.")
                points.append({"date": cells[0].strip(), "revenue": cells[1].strip()})
        if points:
            candidates.append(points)
    if len(candidates) > 1:
        raise NeedsInput("More than one visible revenue table matched.")
    return candidates[0] if candidates else []


def tooltip_points(chart, dates):
    points = []
    for date in dates:
        mark = visible_one(
            chart.get_by_role("button", name=date, exact=True),
            "The chart does not expose a visible interactive point for each date.",
        )
        mark.hover(timeout=2_000)
        tooltip = chart.get_by_role("tooltip").filter(has_text=re.compile(rf"\b{re.escape(date)}\b"))
        tooltip.first.wait_for(state="visible", timeout=2_000)
        note = visible_one(tooltip, "More than one exact value appeared for a date.").inner_text(timeout=2_000)
        amounts = re.findall(r"^(?:Exact )?Revenue\s*:\s*([^\r\n]+)$", note, re.I | re.M)
        if len(amounts) != 1:
            raise NeedsInput("A tooltip did not show one explicitly labelled revenue.")
        points.append({"date": date, "revenue": amounts[0].strip()})
    return points


def rendered_series(chart):
    """Read the series rendered by a visible Chart.js or Plotly chart."""
    return chart.evaluate(r"""() => {
        const visible = el => el.getClientRects().length > 0;
        const result = [];
        const isRevenue = name => /^(?:exact )?revenue(?: \(USD\))?$/i.test(name || "");
        if (typeof window.Chart?.getChart === "function") {
            for (const canvas of [...document.querySelectorAll("canvas")].filter(visible)) {
                const instance = window.Chart.getChart(canvas);
                for (const [i, series] of (instance?.data?.datasets || []).entries()) {
                    if (instance.isDatasetVisible(i) && isRevenue(series.label))
                        result.push({dates: instance.data.labels, values: series.data});
                }
            }
        }
        for (const plot of [...document.querySelectorAll(".js-plotly-plot")].filter(visible)) {
            for (const series of plot.data || []) {
                if (series.visible !== false && series.visible !== "legendonly" && isRevenue(series.name))
                    result.push({dates: series.x, values: series.y});
            }
        }
        return result.length === 1 ? result[0] : null;
    }""")


def series_points(series):
    if not isinstance(series, dict):
        return []
    dates, values = series.get("dates"), series.get("values")
    if not isinstance(dates, list) or not isinstance(values, list) or len(dates) != len(values):
        return []
    return [{"date": date, "revenue": value} for date, value in zip(dates, values, strict=True)]


def bitmap_points(chart, date_controls, dates):
    tooltip = chart.locator("#tooltip[role=status]")
    points = []
    for date in dates:
        button = visible_one(date_controls.filter(has_text=re.compile(rf"^{re.escape(date)}$")),
                             "The chart date button could not be verified.")
        button.click(timeout=3_000)
        if tooltip.inner_text(timeout=2_000).strip() != f"{date} · USD":
            raise NeedsInput("The selected date and visible revenue label did not match.")
        image = tooltip.get_by_role("img", name="Exact revenue shown in digits", exact=True)
        image.wait_for(state="visible", timeout=3_000)
        glyphs = image.evaluate(r"""async img => {
            if (!img.src.startsWith('data:image/png;base64,')) return null;
            await img.decode();
            const width = img.naturalWidth;
            const height = img.naturalHeight;
            const count = (width - 6) / 18;
            if (height !== 33 || !Number.isInteger(count) || count < 1 || count > 16) return null;
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const context = canvas.getContext('2d');
            context.drawImage(img, 0, 0);
            const data = context.getImageData(0, 0, width, height).data;
            const glyphs = [];
            for (let digit = 0; digit < count; digit++) {
                const rows = [];
                for (let y = 0; y < 7; y++) {
                    let row = '';
                    for (let x = 0; x < 5; x++) {
                        const top = 6 + y * 3;
                        const left = 3 + digit * 18 + x * 3;
                        const first = data[4 * (top * width + left)];
                        for (let dy = 0; dy < 3; dy++) {
                            for (let dx = 0; dx < 3; dx++) {
                                const offset = 4 * ((top + dy) * width + left + dx);
                                if (data[offset] !== first || data[offset + 1] !== first
                                    || data[offset + 2] !== first || data[offset + 3] !== 255) return null;
                            }
                        }
                        if (first !== 0 && first !== 255) return null;
                        row += first === 0 ? '1' : '0';
                    }
                    rows.push(row);
                }
                glyphs.push(rows.join('/'));
            }
            return glyphs;
        }""", timeout=3_000)
        if not glyphs or any(glyph not in DIGIT_GLYPHS for glyph in glyphs):
            raise NeedsInput("A visible digit in the revenue image could not be verified.")
        number = "".join(DIGIT_GLYPHS[glyph] for glyph in glyphs)
        points.append({"date": date, "revenue": int(number)})
    return points


def read_observations(chart):
    chart.wait_for_load_state("domcontentloaded", timeout=8_000)
    location = chart.evaluate("({origin: location.origin, path: location.pathname})")
    if location != CHART_LOCATION:
        raise NeedsInput("The chart link did not open the expected first-party chart page.")
    body = chart.locator("body").inner_text(timeout=4_000)
    points = table_points(chart)
    axis = chart.locator("svg text:visible").all_inner_texts()
    date_controls = chart.locator('[aria-label="Dates"]').get_by_role("button")
    if not axis:
        axis = date_controls.all_inner_texts()
    if not points:
        points = series_points(rendered_series(chart))
    if not axis and points and all(isinstance(point["date"], str) for point in points):
        axis = [point["date"] for point in points]
    assignment, dates = chart_labels(body, axis)
    if not points and date_controls.count() and chart.locator("#tooltip[role=status]").count() == 1:
        points = bitmap_points(chart, date_controls, dates)
    points = points or tooltip_points(chart, dates)
    observations = {"assignment": assignment, "date_codes": dates, "points": points}
    try:
        build_report(observations)
    except ValueError:
        raise NeedsInput("The rendered chart did not provide every exact date and revenue.") from None
    return observations


def chart_form(page):
    if page.evaluate("({origin: location.origin, path: location.pathname})") != {
        "origin": EXAM_ORIGIN, "path": EXAM_PATH
    }:
        raise NeedsInput("The official GA6 exam page was not available.")
    question = page.locator(QUESTION)
    chart_link = visible_one(
        question.get_by_role("link", name=CHART_LINK, exact=True), "The GA6 chart window is unavailable."
    )
    field = question.get_by_role("textbox", name=REPORT_FIELD, exact=True)
    if field.count() == 0 and question.get_by_text(REPORT_FIELD, exact=True).count() == 1:
        if question.get_by_text(REPORT_FIELD, exact=True).is_visible():
            field = question.locator("input[type=url]:visible")
    field = visible_one(field, "The official chart permalink field could not be verified.")
    submit = visible_one(
        question.get_by_role("button", name="Submit and grade", exact=True),
        "The official chart grading button could not be verified.",
    )
    return question, chart_link, field, submit


@contextmanager
def open_chart(page, chart_link):
    url = chart_link.evaluate("link => link.href", timeout=2_000)
    parts = urlsplit(url)
    if (f"{parts.scheme}://{parts.netloc}", parts.path) != (EXAM_ORIGIN, CHART_PATH):
        raise NeedsInput("The visible chart link does not point to the first-party chart.")
    chart = page.context.new_page()
    try:
        chart.goto(url, referer=page.url, wait_until="domcontentloaded", timeout=8_000)
        yield chart
    finally:
        chart.close()


def full_save_visible(page):
    saved_score = page.locator("#saved-score")
    return saved_score.is_visible() and bool(
        re.fullmatch(r"Saved:\s*2\s*/\s*2(?:\s*·\s*.+)?", saved_score.inner_text(timeout=2_000).strip())
    )


def confirm_full_save(page):
    if full_save_visible(page):
        return
    toolbar = page.locator("#navbar")
    check = visible_one(
        toolbar.get_by_role("button", name="Check all", exact=True),
        "The GA6 Check all control could not be verified.",
    )
    save = visible_one(
        toolbar.get_by_role("button", name="Save", exact=True),
        "The GA6 Save control could not be verified.",
    )
    check.click(timeout=3_000)
    check.wait_for(state="visible", timeout=10_000)
    toolbar.get_by_role("button", name="Checked: 2 / 2", exact=True).wait_for(state="visible", timeout=10_000)
    save.click(timeout=3_000)
    receipt = page.locator("#submission-status").get_by_role("heading", name="Saved: 2 / 2", exact=True)
    receipt.wait_for(state="visible", timeout=12_000)


def submit_and_grade(page, question, submit):
    rejected = False

    def inspect_response(response):
        nonlocal rejected
        if (response.url != f"{EXAM_ORIGIN}/night-chart-submit" or response.status != 400
                or response.request.method != "POST"):
            return
        try:
            data = response.json()
        except ValueError:
            return
        if isinstance(data, dict):
            error = data.get("error")
            rejected = isinstance(error, str) and error.startswith("Invalid redirect value.")

    page.on("response", inspect_response)
    try:
        submit.click(timeout=3_000)
        try:
            question.get_by_text(FULL_CHART_SCORE).first.wait_for(state="visible", timeout=12_000)
        except Exception:
            if rejected:
                raise GraderUnavailable from None
            raise
    finally:
        page.remove_listener("response", inspect_response)


def report_fingerprint(permalink):
    return sha256(permalink.encode("utf-8")).hexdigest()


def solve_chart(page, publish, *, on_step=lambda _: None, on_report=lambda _: None, previous_reports=()):
    on_step("locate chart form")
    _, link, field, _ = chart_form(page)
    existing = field.input_value(timeout=2_000).strip()
    if existing and report_fingerprint(existing) not in previous_reports:
        raise NeedsInput("The GA6 chart field contains an answer from outside this watcher.")
    on_step("open chart")
    with open_chart(page, link) as chart:
        on_step("read chart values")
        observations = read_observations(chart)

    on_step("publish report")
    permalink = publish(observations)
    if not isinstance(permalink, str) or not PERMALINK.fullmatch(permalink):
        raise NeedsInput("Publishing did not return a full GitHub commit permalink.")

    on_step("prepare submission form")
    question, _, field, submit = chart_form(page)
    current = field.input_value(timeout=2_000).strip()
    if current and current not in {existing, permalink}:
        raise NeedsInput("The GA6 chart field already contains a different answer.")
    on_report(report_fingerprint(permalink))
    if current != permalink:
        field.fill(permalink, timeout=3_000)
    if field.input_value(timeout=2_000) != permalink or not submit.is_enabled():
        raise NeedsInput("The GA6 chart form rejected the verified permalink.")

    on_step("submit report")
    submit_and_grade(page, question, submit)
    on_step("save full score")
    confirm_full_save(page)

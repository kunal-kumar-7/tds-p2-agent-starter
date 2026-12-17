from contextlib import nullcontext
import unittest
from unittest.mock import Mock, patch

from ga6_solve import CHART_LOCATION, EXAM_ORIGIN, GraderUnavailable, NeedsInput, chart_labels, confirm_full_save
from ga6_solve import open_chart, read_observations, report_fingerprint, solve_chart, submit_and_grade


class ChartSolveTest(unittest.TestCase):
    def test_visible_dates_and_assignment_are_independent_of_tooltips(self):
        self.assertEqual(
            chart_labels("GA6\nAssignment ID: QUIZ-42\nDate codes: D01, D02", ["D99"]),
            ("QUIZ-42", ["D01", "D02"]),
        )
        self.assertEqual(
            chart_labels("Assignment: QUIZ-42", ["1,000", " D01 ", "D02"]),
            ("QUIZ-42", ["D01", "D02"]),
        )
        self.assertEqual(
            chart_labels("Assignment ID: QUIZ-42 · Deadline: 17/12/2026, 06:00:00 IST", ["D01", "D02"]),
            ("QUIZ-42", ["D01", "D02"]),
        )
        with self.assertRaises(NeedsInput):
            chart_labels("Assignment ID: QUIZ-42\nAssignment ID: QUIZ-43", ["D01", "D02"])
        with self.assertRaises(NeedsInput):
            chart_labels("Assignment ID: QUIZ-42", ["D01", "D01"])

    def test_visible_table_must_match_independent_expected_dates(self):
        chart = Mock()
        chart.evaluate.return_value = CHART_LOCATION
        chart.locator.return_value.inner_text.return_value = "Assignment ID: QUIZ-42\nDate codes: D01, D02"
        points = [{"date": "D01", "revenue": "$12,345"}, {"date": "D02", "revenue": "$67,890"}]
        with patch("ga6_solve.table_points", return_value=points):
            self.assertEqual(
                read_observations(chart),
                {"assignment": "QUIZ-42", "date_codes": ["D01", "D02"], "points": points},
            )
        with patch("ga6_solve.table_points", return_value=points[:1]), self.assertRaises(NeedsInput):
            read_observations(chart)

    def test_rendered_series_must_match_the_displayed_date_schedule(self):
        chart = Mock()
        chart.evaluate.return_value = CHART_LOCATION
        chart.locator.return_value.inner_text.return_value = "Chart ID: QUIZ-42\nDate codes: D01, D02"
        series = {"dates": ["D01", "D02"], "values": [12345, 67890]}
        with patch("ga6_solve.table_points", return_value=[]), patch(
                "ga6_solve.rendered_series", return_value=series):
            self.assertEqual(read_observations(chart)["points"][1], {"date": "D02", "revenue": 67890})
            series["dates"][1] = "D99"
            with self.assertRaises(NeedsInput):
                read_observations(chart)

    def test_rejects_off_origin_chart_before_navigation(self):
        page, link = Mock(), Mock()
        link.evaluate.return_value = "https://other.example/questionData"
        with self.assertRaises(NeedsInput), open_chart(page, link):
            self.fail("An off-origin chart was opened")
        page.context.new_page.assert_not_called()

    def test_never_publishes_when_extraction_is_inconclusive(self):
        page, chart, publisher = Mock(), Mock(), Mock()
        form = (Mock(), Mock(), Mock(), Mock())
        form[2].input_value.return_value = ""
        with (
            patch("ga6_solve.chart_form", return_value=form),
            patch("ga6_solve.open_chart", return_value=nullcontext(chart)),
            patch("ga6_solve.read_observations", side_effect=NeedsInput("Missing dates")),
            self.assertRaises(NeedsInput),
        ):
            solve_chart(page, publisher)
        publisher.assert_not_called()
        form[-1].click.assert_not_called()

    def test_validate_publish_submit_then_reconcile(self):
        page, chart, question, link, field, submit = (Mock() for _ in range(6))
        observations = {"assignment": "QUIZ-42", "date_codes": ["D01"], "points": [{"date": "D01", "revenue": 10}]}
        permalink = f"https://github.com/test/quiz/blob/{'e' * 40}/report.json"
        publisher = Mock(return_value=permalink)
        steps = Mock()
        field.input_value.side_effect = ["", "", permalink]
        submit.click.side_effect = lambda **_: steps.assert_called_with("submit report")
        with (
            patch("ga6_solve.chart_form", return_value=(question, link, field, submit)),
            patch("ga6_solve.open_chart", return_value=nullcontext(chart)),
            patch("ga6_solve.read_observations", return_value=observations),
            patch("ga6_solve.confirm_full_save") as confirm,
        ):
            solve_chart(page, publisher, on_step=steps)
        publisher.assert_called_once_with(observations)
        field.fill.assert_called_once_with(permalink, timeout=3_000)
        submit.click.assert_called_once_with(timeout=3_000)
        question.get_by_text.return_value.first.wait_for.assert_called_once()
        confirm.assert_called_once_with(page)

    def test_reuses_only_a_report_previously_prepared_by_this_watcher(self):
        page, chart, question, link, field, submit = (Mock() for _ in range(6))
        old = f"https://github.com/test/quiz/blob/{'c' * 40}/report.json"
        current = f"https://github.com/test/quiz/blob/{'d' * 40}/report.json"
        publisher = Mock(return_value=current)
        save_report = Mock()
        field.input_value.return_value = old
        with (
            patch("ga6_solve.chart_form", return_value=(question, link, field, submit)),
            patch("ga6_solve.open_chart", return_value=nullcontext(chart)) as opening,
            patch("ga6_solve.read_observations", return_value={}),
            patch("ga6_solve.confirm_full_save"),
        ):
            with self.assertRaisesRegex(NeedsInput, "outside this watcher"):
                solve_chart(page, publisher)
            opening.assert_not_called()
            publisher.assert_not_called()
            submit.click.assert_not_called()

            field.input_value.side_effect = [old, old, current]
            field.fill.side_effect = lambda *_args, **_kwargs: save_report.assert_called_with(
                report_fingerprint(current))
            solve_chart(page, publisher, on_report=save_report, previous_reports=[report_fingerprint(old)])
            field.fill.assert_called_once_with(current, timeout=3_000)
            submit.click.assert_called_once()

    def test_global_save_requires_a_confirmed_full_check(self):
        page, check, save, full_score = (Mock() for _ in range(4))
        controls = {"Check all": check, "Save": save, "Checked: 2 / 2": full_score}
        page.locator.return_value.get_by_role.side_effect = lambda role, name, **_: controls[name]
        check.count.return_value = save.count.return_value = 1
        full_score.wait_for.side_effect = TimeoutError
        with patch("ga6_solve.full_save_visible", return_value=False), self.assertRaises(TimeoutError):
            confirm_full_save(page)
        check.click.assert_called_once()
        save.click.assert_not_called()

    def test_only_explicit_server_rejection_allows_a_later_retry(self):
        for message, exception in (("Invalid redirect value. Use follow.", GraderUnavailable),
                                   ("Unknown error", TimeoutError)):
            page, question, submit = Mock(), Mock(), Mock()
            response = Mock(url=f"{EXAM_ORIGIN}/night-chart-submit", status=400, request=Mock(method="POST"))
            response.json.return_value = {"error": message}
            submit.click.side_effect = lambda **_: page.on.call_args.args[1](response)
            question.get_by_text.return_value.first.wait_for.side_effect = TimeoutError
            with self.assertRaises(exception):
                submit_and_grade(page, question, submit)
            page.remove_listener.assert_called_once_with(*page.on.call_args.args)


if __name__ == "__main__":
    unittest.main()

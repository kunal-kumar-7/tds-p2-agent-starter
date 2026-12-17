"""Opt-in Chrome replay with the live exam and GitHub entirely mocked."""

import os
import time
import unittest

from ga6_chart import build_report
from ga6_solve import bitmap_points, full_save_visible, solve_chart
from ga6_watch import EXAM_URL, read_chart, wait_for_next_poll


REPORT = "https://github.com/mock-student/charts/blob/" + "b" * 40 + "/report.json"
EXAM = r"""
<!doctype html><meta charset="utf-8">
<nav id="navbar"><span id="saved-score">Saved: 1 / 1</span>
<button id="check">Check all</button><button id="graded" hidden>Checked: 2 / 2</button>
<button id="save">Save</button></nav>
<section id="hq-night-chart-server">
<p id="chart-status">No chart currently available. Best score: 0</p>
<button id="refresh">Refresh status</button>
<div id="chart-form" hidden>
<a href="/questionData" target="_blank">Open your chart</a>
<label>GitHub report permalink <input id="report" type="url"></label>
<button id="submit">Submit and grade</button>
</div></section><section id="submission-status"></section>
<script>
const find = id => document.getElementById(id);
const chart = find('chart-form');
const status = find('chart-status');
window.openSyntheticChart = () => {
  chart.hidden = false;
  status.textContent = 'Chart open. Best score: 0';
  setTimeout(() => { chart.hidden = true; }, 30000);
};
find('refresh').onclick = window.openSyntheticChart;
find('submit').onclick = () => {
  if (!chart.hidden && /^https:\/\/github\.com\/.+\/report\.json$/.test(find('report').value))
    status.textContent = 'Best score: 1';
};
find('check').onclick = () => { find('graded').hidden = status.textContent !== 'Best score: 1'; };
find('save').onclick = () => {
  if (!find('graded').hidden) {
    find('saved-score').textContent = 'Saved: 2 / 2';
    const receipt = document.createElement('h2');
    receipt.textContent = 'Saved: 2 / 2';
    find('submission-status').appendChild(receipt);
  }
};
</script>
"""
CHART = """
<!doctype html><meta charset="utf-8">
<p>Assignment ID: DEMO-30-SECOND</p><p>Date codes: D01, D02</p>
<table><thead><tr><th>Date code</th><th>Exact revenue</th></tr></thead>
<tbody><tr><td>D01</td><td>$123</td></tr><tr><td>D02</td><td>$456</td></tr></tbody></table>
"""


@unittest.skipUnless(os.environ.get("GA6_BROWSER_REPLAY") == "1", "set GA6_BROWSER_REPLAY=1 to run Chrome")
class ChartBrowserReplayTest(unittest.TestCase):
    def test_reads_visible_bitmap_digits_after_date_selection(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
            try:
                page = browser.new_page()
                page.set_content(r"""
<div aria-label="Dates"><button>D01</button></div><div id="tooltip" role="status"></div>
<script>
document.querySelector('button').onclick=()=>{
    const canvas=document.createElement('canvas'); canvas.width=42;canvas.height=33;
    const ctx=canvas.getContext('2d');ctx.fillStyle='#fff';ctx.fillRect(0,0,42,33);
    ctx.fillStyle='#000';
    ['00010/00110/01010/10010/11111/00010/00010',
     '01110/10001/10011/10101/11001/10001/01110'].forEach((digit,i)=>
        digit.split('/').forEach((row,y)=>[...row].forEach((ink,x)=>{
            if(ink==='1')ctx.fillRect(3+i*18+x*3,6+y*3,3,3);
        })));
    const image=document.createElement('img');image.alt='Exact revenue shown in digits';
    image.src=canvas.toDataURL();
    document.querySelector('#tooltip').replaceChildren('D01 · USD',image);
};
</script>""")
                buttons = page.locator('[aria-label="Dates"]').get_by_role("button")
                self.assertEqual(bitmap_points(page, buttons, ["D01"]), [{"date": "D01", "revenue": 40}])
            finally:
                browser.close()

    def test_opens_and_saves_a_synthetic_30_second_chart(self):
        from playwright.sync_api import Error, TimeoutError, sync_playwright

        pages = {EXAM_URL: EXAM, "https://exam.sanand.workers.dev/questionData": CHART}

        def intercept(route):
            if route.request.url in pages:
                route.fulfill(content_type="text/html", body=pages[route.request.url])
            else:
                route.abort()

        def publish(observations):
            self.assertEqual(build_report(observations)["values"], {"D01": 123, "D02": 456})
            return REPORT

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
            try:
                context = browser.new_context(service_workers="block")
                context.route("**/*", intercept)
                page = context.new_page()
                page.goto(EXAM_URL)
                self.assertEqual(read_chart(page, TimeoutError), "closed")
                started = time.monotonic()
                page.evaluate("setTimeout(window.openSyntheticChart, 250)")
                wait_for_next_poll(page, "closed", started, Error)
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual(read_chart(page, TimeoutError, refresh=True), "open")
                solve_chart(page, publish)
                self.assertTrue(full_save_visible(page))
                duration = time.monotonic() - started
                self.assertLess(duration, 30)
                print(f"Offline Chrome replay saved the synthetic grade in {duration:.2f}s.")
            finally:
                browser.close()

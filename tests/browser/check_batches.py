"""Run a real batch, safely retry an uncertain submission, reload and export both formats."""

import argparse
import csv
import io
import json

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url + "#batches/new/starter-0")
    pane = page.get_by_role("region", name="Batch runs")
    review = pane.get_by_role("button", name="Review batch")
    count = pane.locator(".bt-total")
    text = pane.get_by_label("Dataset", exact=True)

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def download(label: str) -> str:
        with page.expect_download() as item:
            click(label)
        return item.value.path().read_text(encoding="utf-8")

    def mobile() -> None:
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    expect(count).to_have_text("4 rows / 32")
    text.fill("One\n\nTwo")
    expect(count).to_have_text("2 rows / 32")
    text.fill("A\n" * 33)
    expect(review).to_be_disabled()
    pane.get_by_label("Input format").select_option("json")
    text.fill('[{"prompt":"hello"}, "omega"]')
    expect(count).to_have_text("2 rows / 32")
    text.fill('[{"prompt":""}]')
    expect(review).to_be_disabled()
    pane.get_by_label("Input format").select_option("csv")
    for malformed in ("prompt,prompt\na,b", 'prompt\n"open', "prompt\na,b"):
        text.fill(malformed)
        expect(review).to_be_disabled()

    with page.expect_file_chooser() as chooser:
        click("Import file")
    chooser.value.set_files(
        {
            "name": "records.csv",
            "mimeType": "text/csv",
            "buffer": b'id,prompt\r\nprivate,"Set the ""launch"",\nthen go."\r\n42,=1+2\r\n',
        }
    )
    expect(count).to_have_text("2 rows / 32")
    mobile()
    pane.get_by_label("Batch name").fill("Runefleet notes")
    review.click()
    dialog = page.get_by_role("dialog", name="Review batch")
    expect(dialog.get_by_text("Local operations only. No provider calls.")).to_be_visible()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")

    accepted = []

    def drop_response(route: Route) -> None:
        if route.request.method != "POST":
            route.continue_()
            return
        assert "private" not in route.request.post_data
        response = route.fetch()
        assert response.status == 202, response.text()
        accepted.append(response.json())
        if len(accepted) == 1:
            route.abort()
        else:
            route.fulfill(response=response)

    page.route("**/studio/api/batches", drop_response)
    click("Save & start 2 runs")
    click("Retry batch")
    expect(pane.get_by_role("heading", name="Batch complete")).to_be_visible()
    assert len(accepted) == 2
    first, second = accepted
    assert first["id"] == second["id"]
    assert [r["run_id"] for r in first["rows"]] == [r["run_id"] for r in second["rows"]]
    assert page.url == url + "#batches/" + first["id"]
    page.unroute("**/studio/api/batches", drop_response)
    page.reload()
    expect(pane.get_by_role("heading", name="Batch complete")).to_be_visible()
    mobile()
    export = json.loads(download("JSON"))
    assert export["completed"] == export["total"] == 2 and export["id"] == first["id"]
    row = export["rows"][0]
    assert row["prompt"] == 'Set the "launch",\nthen go.'
    assert '- [ ] Set the "launch",' in row["outputs"]["digest"]
    table = list(csv.DictReader(io.StringIO(download("CSV"))))
    assert table[0]["prompt"] == row["prompt"]
    assert table[0]["output.digest"] == row["outputs"]["digest"]
    assert table[1]["prompt"] == "'=1+2" and export["rows"][1]["prompt"] == "=1+2"
    pane.get_by_label("Filter by status").select_option("failed")
    expect(pane.get_by_text("No rows match this filter.")).to_be_visible()
    pane.get_by_label("Filter by status").select_option("completed")
    click("Open run")
    expect(page.locator("#detail-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    click("Reuse inputs")
    expect(pane.get_by_label("Batch name")).to_have_value("Runefleet notes copy")
    assert json.loads(text.input_value()) == [r["prompt"] for r in export["rows"]]
    expect(pane.locator("select option:checked").first).to_contain_text("Meeting digest · v1")
    with page.expect_response("**/studio/api/batches"):
        click("Refresh batches")
    expect(pane.locator(".bt-history button").first).to_be_enabled()
    assert json.loads(text.input_value()) == [r["prompt"] for r in export["rows"]]
    expect(pane.locator(".bt-record").first).to_contain_text("Runefleet notes")
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(viewport={"width": 1440, "height": 960}), args.url)
        browser.close()
    print("Batches import, deduplication, recovery, exports and mobile checks passed.")

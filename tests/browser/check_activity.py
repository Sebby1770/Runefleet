"""Trace a deployment through the activity timeline and export a filtered snapshot."""

import argparse
import json
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api = url + "api/"
    name = "activity-" + uuid4().hex[:8]
    endpoint = "deployments/" + name
    panel = page.locator('[data-panel="activity"]')
    rows = panel.locator(".ac-row")
    inspector = panel.get_by_role("complementary", name="Event details")
    link = url + "#activity/endpoint/" + name
    prompt = "pilot " + uuid4().hex

    def post(path, data, status=201):
        response = page.request.post(api + path, data=data)
        assert response.status == status, response.text()
        return response.json()

    def run(path, **kwargs):
        job = post(path, {"prompt": prompt, "request_key": uuid4().hex, **kwargs}, 202)
        assert page.request.get(api + "runs/" + job["id"] + "/events").ok
        return job["id"]

    def click(label):
        panel.get_by_role("button", name=label, exact=True).click()

    flow = post(
        "blueprints",
        {
            "definition": {
                "name": name,
                "nodes": [{"name": "Summary", "id": "summary", "operation": "clean"}],
            },
            "request_key": uuid4().hex,
        },
    )
    suite = post(
        "test-suites",
        {
            "name": "Activity checks",
            "blueprint_id": flow["blueprint_id"],
            "cases": [
                {
                    "name": "Pilot",
                    "prompt": prompt,
                    "checks": [{"node": "summary", "kind": "contains", "value": "pilot"}],
                }
            ],
        },
    )
    report = post(
        "test-reports",
        {
            "workflow_id": flow["id"],
            "suite_id": suite["id"],
            "suite_version": 1,
            "run_ids": [run("runs", workflow_id=flow["id"])],
        },
    )
    post(
        endpoint,
        {
            "action": "promote",
            "base_revision": 0,
            "request_key": uuid4().hex,
            "report_id": report["id"],
        },
    )
    post("health/" + name + "/policy", {"base_version": 0, "required_text": "pilot"})
    first = run(endpoint + "/runs")
    expected = {"run.created", "deployment.run", "health.policy", "deployment.promote"}

    def small_page(route: Route):
        # Shorten interactive pages so export and load-more both hit the real cursor API.
        parts = urlsplit(route.request.url)
        params = parse_qs(parts.query)
        params.setdefault("limit", ["2"])
        route.continue_(url=parts._replace(query=urlencode(params, doseq=True)).geturl())

    page.route(api + "activity?*", small_page)
    page.goto(link)
    expect(rows).to_have_count(2)
    expect(panel.get_by_label("Filter by endpoint")).to_have_value(name)
    expect(panel).not_to_contain_text(prompt)
    # Additional events must stay outside the current snapshot and the export.
    second = run(endpoint + "/runs")
    with page.expect_download() as download:
        click("Export JSON")
    text = download.value.path().read_text(encoding="utf-8")
    assert first in text and second not in text and prompt not in text
    data = json.loads(text)
    assert data["total"] == 4
    assert {e["action"] for e in data["events"]} == expected
    assert {e["endpoint"] for e in data["events"]} == {name}
    click("Load more events")
    expect(rows).to_have_count(4)
    expect(panel).to_contain_text("Version promoted")
    click("Refresh activity")
    expect(panel.locator(".ac-indicator")).to_contain_text("2 of 6 events")
    panel.get_by_label("Filter by family").select_option("run")
    expect(panel.locator(".ac-indicator")).to_contain_text("2 of 2 events")
    search = panel.get_by_role("searchbox")
    search.fill(prompt)
    expect(panel).to_contain_text("No matching events")
    search.fill(first)
    expect(rows).to_have_count(1)
    expect(inspector).to_contain_text(first)
    click("Inspect run")
    expect(page.get_by_role("dialog")).to_contain_text(prompt)
    page.keyboard.press("Escape")
    bar = panel.locator(".ac-bar:enabled").first
    bar.press("Enter")
    expect(panel.locator(".ac-chip")).to_be_visible()
    expect(bar).to_be_focused()
    bar.press("Enter")
    expect(panel.locator(".ac-chip")).to_have_count(0)
    click("Fit activity")
    expect(panel.get_by_role("button", name="Fit activity")).to_have_attribute(
        "aria-pressed", "false"
    )
    click("Clear filters")
    expect(page).to_have_url(url + "#activity")
    page.goto(link)
    expect(panel.get_by_label("Filter by endpoint")).to_have_value(name)
    panel.get_by_label("Filter by action").select_option("health.policy")
    expect(rows).to_have_count(1)
    expect(inspector).to_contain_text("health.policy")
    for width in [1100, 851, 850, 390, 320]:
        page.set_viewport_size({"width": width, "height": 860})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    rows.first.click()
    expect(inspector).to_have_count(0)
    rows.first.press("Enter")
    expect(inspector).to_be_visible()
    expect(inspector).to_be_focused()
    page.keyboard.press("Escape")
    expect(rows.first).to_be_focused()
    click("Open monitoring")
    expect(page).to_have_url(url + "#monitoring/" + name)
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
    print(
        "Activity history, snapshot export, filtering, keyboard, mobile and evidence links passed."
    )

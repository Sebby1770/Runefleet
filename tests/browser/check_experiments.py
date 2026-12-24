"""Run paired workflow tests, recover a lost reply and inspect the recorded evidence."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    title = "Checklist comparison " + uuid4().hex[:8]
    api = url + "api/"
    panel = page.locator('[data-panel="experiments"]')
    dialog = page.get_by_role("dialog")

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def fits(width: int) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for modal in dialog.all():
            assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")

    def save(path: str, data: dict) -> dict:
        response = page.request.post(api + path, data=data)
        assert response.status == 201, response.text()
        return response.json()

    def publish(operation: str, **fields: object) -> dict:
        return save(
            "blueprints",
            {
                "definition": {
                    "name": title,
                    "nodes": [{"name": "Tasks", "id": "tasks", "operation": operation}],
                },
                "request_key": uuid4().hex,
                **fields,
            },
        )

    first = publish("clean")
    second = publish("checklist", blueprint_id=first["blueprint_id"], base_version=1)
    prompt = "Review the pilot.\nReview the pilot."
    suite = save(
        "test-suites",
        {
            "name": "Action checks",
            "blueprint_id": first["blueprint_id"],
            "cases": [
                {
                    "name": "Preserve owners",
                    "prompt": "Alex will review the pilot.",
                    "checks": [{"node": "tasks", "kind": "contains", "value": "Alex"}],
                },
                {
                    "name": "Remove duplicates",
                    "prompt": prompt,
                    "checks": [
                        {"node": "tasks", "kind": "equals", "value": "- [ ] Review the pilot."}
                    ],
                },
            ],
        },
    )

    pins = "/".join((second["id"], suite["id"], str(suite["version"]), first["id"]))
    page.goto(url + "#experiments/new/" + pins)
    before = panel.get_by_role("combobox", name="Baseline version")
    after = panel.get_by_role("combobox", name="Candidate version")
    expect(before).to_have_value(first["id"])
    expect(after).to_have_value(second["id"])
    panel.get_by_label("Experiment name").fill(title)
    before.select_option(second["id"])
    expect(panel.get_by_role("button", name="Review experiment")).to_be_disabled()
    before.select_option(first["id"])
    panel.get_by_role("combobox", name="Trials per case").select_option("2")
    panel.get_by_label("Latency (ms)").fill("60000")
    panel.get_by_label("Cost (USD)").fill("0.01")
    expect(panel.locator(".xp-cost")).to_contain_text("8 runs")
    fits(320)
    click("Review experiment")
    expect(dialog).to_contain_text("Start 8 runs")
    fits(320)

    # Lose the reply *after* the write transaction. A retry must recover the
    # original experiment and all eight run IDs, including any completed runs.
    endpoint = api + "experiments"
    accepted = []

    def drop_reply(route: Route) -> None:
        response = route.fetch()
        assert response.status == 202, response.text()
        accepted.append(response.json()["id"])
        route.abort()

    page.route(endpoint, drop_reply, times=1)
    click("Start 8 runs")
    expect(dialog.get_by_role("alert")).to_be_visible()
    with page.expect_response(endpoint) as retry:
        click("Start 8 runs")
    assert retry.value.status == 202, retry.value.text()
    experiment = retry.value.json()
    assert accepted == [experiment["id"]]
    assert experiment["suite_id"] == suite["id"] and experiment["repeats"] == 2
    link = url + "#experiments/" + experiment["id"]
    detail = endpoint + "/" + experiment["id"]
    expect(page).to_have_url(link)
    expect(panel.locator(".xp-decision")).to_contain_text(
        "Candidate passed every trial", timeout=25000
    )
    expect(panel.locator(".xp-delta")).to_contain_text("+50 pp")
    expect(panel.locator(".xp-evidence")).to_contain_text("Improvement")
    for width in (320, 390, 590, 744, 850, 851, 1021, 1181, 1440):
        fits(width)

    click("Unchanged (1)")
    expect(panel.locator(".xp-evidence")).to_contain_text("Preserve owners")
    click("Improved (1)")
    click("Trial 2")
    expect(page).to_have_url(link + "/4")
    page.reload()
    expect(panel.get_by_role("button", name="Trial 2")).to_have_attribute("aria-pressed", "true")
    expect(panel.locator(".xp-evidence")).to_contain_text("Output did not match exactly")
    case = page.request.get(detail).json()["cases"][1]
    click("Compare outputs")
    expect(dialog.get_by_role("combobox", name="Run A")).to_have_value(
        case["baseline"][1]["run_id"]
    )
    expect(dialog.get_by_role("combobox", name="Run B")).to_have_value(
        case["candidate"][1]["run_id"]
    )
    page.keyboard.press("Escape")
    click("Inspect candidate")
    expect(dialog).to_contain_text("Review the pilot.")
    page.keyboard.press("Escape")

    click("Create test report")
    fits(320)
    with page.expect_response(detail + "/report") as report:
        click("Save report")
    assert report.value.status == 201, report.value.text()
    expect(page).to_have_url(url + "#tests/report/" + report.value.json()["report_id"])
    expect(page.get_by_role("button", name="Deploy workflow")).to_be_visible()
    page.goto(link)
    expect(panel.get_by_role("button", name="View candidate report")).to_be_visible()
    click("Run again")
    expect(panel.get_by_label("Cost (USD)")).to_have_value("0.01")
    expect(panel.get_by_role("combobox", name="Trials per case")).to_have_value("2")
    after.select_option(first["id"])
    before.select_option(second["id"])
    panel.get_by_label("Experiment name").fill(title + " reversed")
    click("Review experiment")
    click("Start 8 runs")
    expect(panel.locator(".xp-decision")).to_contain_text("Hold candidate", timeout=25000)
    expect(panel.locator(".xp-evidence")).to_contain_text("Regression")
    expect(panel.get_by_role("button", name="Create test report")).to_have_count(0)
    click("All experiments")
    panel.get_by_label("Search experiments").fill(title + " reversed")
    expect(panel.locator(".xp-entry")).to_have_count(1)
    fits(320)
    fits(1440)

    def viewer(route: Route) -> None:
        response = route.fetch()
        data = response.json()
        data["identity"]["role"] = "viewer"
        route.fulfill(response=response, json=data)

    page.route(api + "workflows", viewer)
    page.goto(link)
    page.reload()
    expect(panel.get_by_role("button", name="View candidate report")).to_be_visible()
    expect(panel.get_by_role("button", name="Run again")).to_have_count(0)
    with page.expect_download() as brief:
        click("Download brief")
    html = brief.value.path().read_text(encoding="utf-8")
    assert title in html and "Review the pilot." not in html and "<script" not in html
    click("Open packages")
    expect(page).to_have_url(url + "#packages/" + pins)
    page.goto(url + "#experiments/new")
    expect(panel).to_contain_text("An operator can start a new experiment.")
    expect(panel.locator("form")).to_have_count(0)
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
        "Experiments, lost reply recovery, paired evidence, report handoff and mobile checks passed."
    )

"""Test traffic rehearsal, lost replies, evidence navigation and viewer permissions."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api = url + "api/"
    name = "rehearse-" + uuid4().hex[:8]
    endpoint = "deployments/" + name
    panel = page.locator('[data-panel="rehearsals"]')
    dialog = page.get_by_role("dialog")

    def click(label):
        page.get_by_role("button", name=label, exact=True).click()

    def fits(width):
        page.set_viewport_size({"width": width, "height": 860})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        for modal in dialog.all():
            assert modal.evaluate("el => el.scrollWidth <= el.clientWidth"), width

    def post(path, data, status=201):
        response = page.request.post(api + path, data=data)
        assert response.status == status, response.text()
        return response.json()

    def request(prompt, workflow=None):
        data = {"prompt": prompt, "request_key": uuid4().hex}
        if workflow:
            data["workflow_id"] = workflow
        job = post("runs" if workflow else endpoint + "/runs", data, 202)
        assert page.request.get(api + "runs/" + job["id"] + "/events").ok
        return job["id"]

    def save(operation, **fields):
        return post(
            "blueprints",
            {
                "definition": {
                    "name": name,
                    "nodes": [{"name": "Summary", "id": "summary", "operation": operation}],
                },
                "request_key": uuid4().hex,
                **fields,
            },
        )

    before = save("clean")
    after = save("brief", blueprint_id=before["blueprint_id"], base_version=1)
    sample = "Keep the pilot."
    suite = post(
        "test-suites",
        {
            "name": "Meeting checks",
            "blueprint_id": before["blueprint_id"],
            "cases": [
                {
                    "name": "Pilot",
                    "prompt": sample,
                    "checks": [{"node": "summary", "kind": "contains", "value": "pilot"}],
                }
            ],
        },
    )
    report = post(
        "test-reports",
        {
            "workflow_id": before["id"],
            "suite_id": suite["id"],
            "suite_version": 1,
            "run_ids": [request(sample, before["id"])],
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
    policy = "health/" + name + "/policy"
    post(policy, {"base_version": 0, "required_text": "pilot"})
    first = request("Discuss hiring. Review customer notes. Book lunch. Confirm the pilot.")
    second = request("No updates for today.")
    third = request("Pilot on Wednesday.")
    start = url + "#rehearsals/new/" + name + "/"
    page.goto(start + first)
    expect(panel.get_by_role("checkbox", checked=True)).to_have_count(1)
    page.goto(start + after["id"])
    expect(panel.get_by_role("checkbox", checked=True)).to_have_count(0)
    expect(panel.get_by_label("Candidate version")).to_have_value(after["id"])
    expect(panel.get_by_role("button", name="Review rehearsal")).to_be_disabled()
    panel.get_by_label("Rehearsal name").fill("Summary " + name)
    search = panel.get_by_role("searchbox")
    search.fill("lunch")
    expect(panel.get_by_role("checkbox")).to_have_count(1)
    click("Add latest")
    search.fill("")
    panel.get_by_label("Filter recorded requests").select_option("breach")
    expect(panel.get_by_role("checkbox")).to_have_count(1)
    click("Add latest")
    panel.get_by_label("Filter recorded requests").select_option("")
    panel.get_by_label("Include request " + third[:8]).check()
    expect(panel.get_by_role("checkbox", checked=True)).to_have_count(3)
    for width in (320, 385, 851, 935, 1440):
        fits(width)
    click("Review rehearsal")
    expect(dialog).to_contain_text("Start 3 runs")
    fits(320)
    accepted = []

    def drop_reply(route: Route):
        response = route.fetch()
        assert response.status == 202, response.text()
        accepted.append(response.json()["id"])
        route.abort()

    # Replaying recorded inputs must never enqueue paid work twice on a retry.
    page.route(api + "rehearsals", drop_reply, times=1)
    click("Start 3 runs")
    expect(dialog.get_by_role("alert")).to_be_visible()
    with page.expect_response(api + "rehearsals") as retried:
        click("Start 3 runs")
    result = retried.value.json()
    assert accepted == [result["id"]]
    assert [p["baseline"]["id"] for p in result["pairs"]] == [first, second, third]
    link = url + "#rehearsals/" + result["id"]
    expect(page).to_have_url(link)
    expect(panel.locator(".rh-decision")).to_contain_text("1 regression", timeout=25000)
    expect(panel.locator(".rh-evidence")).to_contain_text("Required text missing")
    expect(panel.locator(".rh-hero")).to_contain_text("33.3%")
    for width in (320, 390, 590, 760, 850, 851, 921, 1151, 1440):
        fits(width)
    expect(panel.locator(".rh-thread")).to_have_count(3)
    panel.locator('.rh-thread[data-pair="2"] circle').click()
    expect(page).to_have_url(link + "/3")
    expect(panel.locator(".rh-evidence")).to_contain_text("Pilot on Wednesday.")
    click("Still failing (1)")
    expect(panel.locator(".rh-evidence")).to_contain_text("No updates for today")
    expect(page).to_have_url(link + "/2")
    page.reload()
    expect(panel.locator(".rh-evidence")).to_contain_text("No updates for today")
    click("Regressions (1)")
    click("Compare outputs")
    expect(dialog.get_by_role("combobox", name="Run A")).to_have_value(first)
    expect(dialog.get_by_role("combobox", name="Run B")).to_have_value(
        result["pairs"][0]["candidate"]["id"]
    )
    page.keyboard.press("Escape")
    with page.expect_download() as brief:
        click("Download brief")
    html = brief.value.path().read_text(encoding="utf-8")
    assert name in html and "Discuss hiring" not in html and "<script" not in html
    current = page.request.get(api + endpoint).json()
    assert current["deployment"]["revision"] == 1
    assert {r["id"] for r in current["runs"]} == {first, second, third}
    post(policy, {"base_version": 1})
    click("Refresh rehearsal")
    expect(panel.locator(".rh-warning")).to_contain_text("earlier configuration")
    expect(panel.locator(".rh-decision")).to_contain_text("1 regression")
    click("All rehearsals")
    panel.get_by_role("searchbox").fill(name)
    expect(panel.locator(".rh-entry")).to_have_count(1)
    fits(320)
    panel.locator(".rh-entry").click()
    click("Create test suite")
    expect(page).to_have_url(url + "#tests/rehearsal/" + result["id"])

    def viewer(route: Route):
        response = route.fetch()
        data = response.json()
        data["identity"]["role"] = "viewer"
        route.fulfill(response=response, json=data)

    page.route(api + "workflows", viewer)
    page.goto(link)
    page.reload()
    expect(panel.locator(".rh-evidence")).to_contain_text("Required text missing")
    for label in ("Create test suite", "New rehearsal", "Cancel rehearsal"):
        expect(panel.get_by_role("button", name=label)).to_have_count(0)
    page.goto(start + first)
    expect(panel).to_contain_text("Only operators")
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
    print("Traffic selection, retry, paired outcomes, mobile views and read-only access passed.")

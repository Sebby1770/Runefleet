"""Exercise two tested promotions, a real request and a mobile rollback in Studio."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    name = "meeting-notes-" + uuid4().hex[:8]
    endpoint = url + "api/deployments/" + name
    dialog = page.get_by_role("dialog")
    panel = page.locator('[data-panel="deployments"]')

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def test_and_deploy(version: int) -> dict:
        click("Test workflow")
        with page.expect_response("**/studio/api/blueprints") as saved:
            click("Save & open tests")
        assert saved.value.status == 201
        entry = saved.value.json()
        assert entry["version"] == version
        expect(page.get_by_label("Workflow version", exact=True)).to_have_value(entry["id"])
        with page.expect_response("**/studio/api/test-reports", timeout=25000) as graded:
            click("Run 3 cases")
            if version == 1:
                click("Save & run tests")
        assert graded.value.status == 201
        report = graded.value.json()
        assert report["passed"] == 3 and report["workflow_id"] == entry["id"]
        click("Deploy workflow")
        expect(page).to_have_url(url + "#deployments/promote/" + report["id"])
        return report

    def change(label: str) -> dict:
        with page.expect_response(
            lambda response: response.url == endpoint and response.request.method == "POST"
        ) as mutation:
            click(label)
        assert mutation.value.status == 201, mutation.value.text()
        expect(page).to_have_url(url + "#deployments/" + name)
        return mutation.value.json()

    def fits(width: int) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.goto(url + "#builder")
    click("Open workflow library")
    dialog.get_by_role("button", name="Meeting digest").last.click()
    first = test_and_deploy(1)
    page.get_by_label("Endpoint name", exact=True).fill(name)
    fits(320)
    created = change("Create endpoint")
    assert created["report_id"] == first["id"] and created["revision"] == 1

    click("Send request")
    dialog.get_by_label("Task prompt").fill("Maya will schedule a demo next week.")
    # Lose the first reply after the server accepts the task. Resubmitting
    # the unchanged form must recover that run, even for billable profiles.
    accepted = []

    def drop_reply(route: Route) -> None:
        response = route.fetch()
        assert response.status == 202
        accepted.append(response.json()["id"])
        route.abort()

    page.route(endpoint + "/runs", drop_reply, times=1)
    click("Start run")
    expect(dialog.get_by_role("alert")).to_be_visible()
    with page.expect_response(endpoint + "/runs") as request:
        click("Start run")
    assert request.value.status == 202, request.value.text()
    assert request.value.request.post_data_json["expected_revision"] == 1
    run = request.value.json()
    assert accepted == [run["id"]]
    assert run["workflow_id"] == first["workflow_id"] and run["deployment_revision"] == 1
    expect(panel.get_by_text("Completed", exact=True)).to_be_visible(timeout=12000)
    fits(390)
    click("Pause endpoint")
    assert change("Confirm pause")["paused"]
    click("Resume endpoint")
    assert not change("Confirm resume")["paused"]
    expect(panel.get_by_role("button", name="Pause endpoint")).to_be_visible()

    page.set_viewport_size({"width": 1440, "height": 960})
    page.goto(url + "#tests/report/" + first["id"])
    click("Edit workflow")
    click("Edit Digest")
    page.get_by_label("Output note", exact=True).fill("Reviewed by the product team.")
    second = test_and_deploy(2)
    assert second["suite_id"] == first["suite_id"]
    expect(page.get_by_role("combobox", name="Deployment target", exact=True)).to_have_value(name)
    promoted = change("Promote version")
    assert promoted["report_id"] == second["id"] and promoted["revision"] == 4
    page.reload()
    expect(panel.get_by_role("button", name="Roll back to v1")).to_be_visible()
    fits(320)
    click("Roll back to v1")
    restored = change("Confirm rollback")
    assert restored["report_id"] == first["id"] and restored["target_revision"] == 1
    detail = page.request.get(endpoint).json()
    assert detail["deployment"] == restored
    assert [item["action"] for item in detail["history"]] == [
        "rollback",
        "promote",
        "resume",
        "pause",
        "promote",
    ]
    assert detail["runs"][0]["id"] == run["id"]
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
    print("Deployment promotions, durable request, pause, resume and mobile rollback passed.")

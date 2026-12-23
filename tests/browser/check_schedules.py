"""Schedule real runs, recover a lost reply and rebind a changed deployment on mobile."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api = url + "api/"
    name = "weekly-review-" + uuid4().hex[:8]
    endpoint = api + "deployments/" + name
    schedules = api + "schedules"
    panel = page.get_by_role("region", name="Workflow schedules")
    dialog = page.get_by_role("dialog")

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def fits(width: int) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for modal in dialog.all():
            assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")

    def deploy(action: str, base: int, **fields: str) -> None:
        reply = page.request.post(
            endpoint,
            data={"action": action, "base_revision": base, "request_key": uuid4().hex, **fields},
        )
        assert reply.status == 201, reply.text()
        assert reply.json()["revision"] == base + 1

    # Use an isolated endpoint from an existing passing offline report.
    candidates = page.request.get(api + "deployments").json()["candidates"]
    report = next(c for c in candidates if not c["requires_agents"])
    deploy("promote", 0, report_id=report["report_id"])
    page.goto(url + "#deployments/" + name)
    click("Schedule run")
    expect(page).to_have_url(url + "#schedules/new/" + name)
    expect(panel.get_by_role("combobox", name="Endpoint", exact=True)).to_have_value(name)
    title = "Weekly follow-up " + name[-8:]
    prompt = "Lee will review the weekly demo."
    panel.get_by_label("Schedule name").fill(title)
    panel.get_by_label("Task prompt").fill(prompt)
    panel.get_by_label("Frequency").select_option(label="Custom interval")
    panel.get_by_label("Minutes between runs").fill("30")
    panel.get_by_label("Total runs").fill("3")
    fits(320)
    with page.expect_response(schedules + "/preview") as preview:
        click("Review schedule")
    assert preview.value.ok and len(preview.value.json()["preview"]) == 3
    expect(dialog).to_contain_text(prompt)
    fits(320)

    # The server accepts the first write. Losing its response must not duplicate a schedule.
    accepted = []

    def drop_reply(route: Route) -> None:
        reply = route.fetch()
        assert reply.status == 201
        accepted.append(reply.json()["id"])
        route.abort()

    page.route(schedules, drop_reply, times=1)
    click("Create schedule")
    expect(dialog.get_by_role("alert")).to_be_visible()
    with page.expect_response(schedules) as retry:
        click("Create schedule")
    assert retry.value.status == 201, retry.value.text()
    item = retry.value.json()
    assert accepted == [item["id"]]
    assert item["interval_seconds"] == 1800 and item["max_runs"] == 3
    detail = schedules + "/" + item["id"]
    link = url + "#schedules/" + item["id"]
    expect(page).to_have_url(link)
    expect(panel.locator(".sc-event")).to_contain_text("Completed", timeout=15000)
    sent = page.request.get(detail).json()["occurrences"]
    assert len(sent) == 1 and sent[0]["revision"] == 1
    assert page.request.get(endpoint).json()["runs"][0]["id"] == sent[0]["run_id"]
    fits(320)
    fits(390)
    click("Inspect run")
    expect(dialog).to_contain_text(prompt)
    page.keyboard.press("Escape")

    def change(action: str) -> dict:
        click("Review revision" if action == "rebind" else action.capitalize() + " schedule")
        if action == "rebind":
            expect(dialog).to_contain_text("r3")
            expect(dialog).to_contain_text(prompt)
        fits(320)
        with page.expect_response(
            lambda r: r.url == detail and r.request.method == "POST"
        ) as response:
            click("Confirm " + action)
        assert response.value.status == 200, response.value.text()
        return response.value.json()

    assert change("pause")["status"] == "paused"
    expect(panel.get_by_role("button", name="Resume schedule")).to_be_visible()
    assert change("resume")["status"] == "scheduled"
    expect(panel.get_by_role("button", name="Pause schedule")).to_be_visible()
    deploy("pause", 1)
    deploy("resume", 2)
    page.reload()
    expect(panel).to_contain_text("Endpoint revision changed")
    assert change("rebind")["revision"] == 3
    expect(panel).to_contain_text(name + " · r3")

    click("All schedules")
    expect(panel.locator(".sc-day")).to_have_count(7)
    panel.get_by_label("Find a schedule").fill(title)
    click("Scheduled")
    row = panel.locator(".sc-entry")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("1 of 3 sent")
    for width in (320, 390, 745, 851, 1100, 1440):
        fits(width)
    row.click()
    expect(page).to_have_url(link)
    assert change("stop")["status"] == "stopped"
    expect(panel).to_contain_text("No new requests will be sent.")
    expect(panel.get_by_role("button", name="Resume schedule")).to_have_count(0)
    final = page.request.get(detail).json()
    assert final["next_at"] is None and final["occurrences"] == sent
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
        "Schedule preview, durable timer, lost reply, mobile controls and revision review passed."
    )

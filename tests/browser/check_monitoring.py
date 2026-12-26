"""Exercise policy changes, evidence, and incident triage against a real deployment."""

import argparse
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(9000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    panel = page.get_by_role("region", name="Endpoint monitoring")
    dialog = page.get_by_role("dialog")

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def fits(width: int) -> None:
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for modal in dialog.all():
            assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")

    # Both the demo and check_deployments seed a passing offline report.
    api = url + "api/"
    name = "health-check-" + uuid4().hex[:8]
    endpoint = api + "deployments/" + name
    candidates = page.request.get(api + "deployments").json()["candidates"]
    report = next(
        c for c in candidates if c["workflow_name"] == "Meeting digest" and not c["requires_agents"]
    )
    deploy = page.request.post(
        endpoint,
        data={
            "request_key": uuid4().hex,
            "action": "promote",
            "base_revision": 0,
            "report_id": report["report_id"],
        },
    )
    assert deploy.status == 201, deploy.text()
    page.goto(url + "#monitoring")
    row = panel.locator(".mn-endpoint").filter(has_text=name)
    expect(row).to_contain_text("No results")
    fits(320)
    with page.expect_download() as file:
        click("Download status report")
    assert file.value.suggested_filename == "runefleet-status.html"
    html = file.value.path().read_text(encoding="utf-8")
    assert name in html and "Workspace status" in html and "<script" not in html
    row.click()
    expect(panel).to_contain_text("Latency will appear after a request finishes.")
    fits(1440)
    click("Edit checks")
    click("Preview impact")
    expect(dialog.locator(".mn-impact")).to_contain_text("No requests to assess yet")
    click("Cancel")
    expect(panel.get_by_role("button", name="Rehearse version")).to_be_visible()

    runs = []
    for text in ("Pilot kickoff", "Review onboarding", "Finish pilot"):
        response = page.request.post(
            endpoint + "/runs",
            data={"prompt": text, "request_key": uuid4().hex, "expected_revision": 1},
        )
        assert response.status == 202, response.text()
        run_id = response.json()["id"]
        assert page.request.get(api + "runs/" + run_id + "/events").ok
        runs.append(run_id)
    click("Refresh monitoring")
    expect(panel.locator(".mn-dot")).to_have_count(3)
    expect(panel.locator(".mn-stats")).to_contain_text("100%")
    # Saving a stale editor must leave a teammate's changes in place.
    click("Edit checks")
    policy = api + "health/" + name + "/policy"
    change = page.request.post(policy, data={"base_version": 0, "forbidden_text": "blocked"})
    assert change.status == 201
    dialog.get_by_label("Required text", exact=True).fill("pilot")
    preview = api + "health/" + name + "/preview"
    with page.expect_response(preview) as stale:
        click("Preview impact")
    assert stale.value.status == 409
    expect(dialog.get_by_role("alert")).to_contain_text("checks changed")
    with page.expect_response(policy) as conflict:
        click("Save checks")
    assert conflict.value.status == 409
    expect(dialog.get_by_role("alert")).to_contain_text("checks changed")
    click("Cancel")
    click("Refresh monitoring")
    click("Edit checks")
    expect(dialog.get_by_label("Forbidden text", exact=True)).to_have_value("blocked")
    dialog.get_by_label("Required text", exact=True).fill("pilot")
    dialog.get_by_label("Latency limit (ms)", exact=True).fill("60000")
    dialog.get_by_label("Cost limit (USD)", exact=True).fill("0.01")
    before = page.request.get(api + "health/" + name).json()
    click("Preview impact")
    scores = dialog.locator(".mn-impact .mn-score")
    expect(scores.first).to_contain_text("100%")
    expect(scores.last).to_contain_text("66.67%")
    expect(dialog.locator(".mn-difference")).to_contain_text("Required text missing")
    click("All · 3")
    expect(dialog.locator(".mn-change")).to_have_count(3)
    click("New breaches · 1")
    expect(dialog.locator(".mn-change")).to_contain_text(runs[1][:8])
    dialog.get_by_role("button", name="Inspect run").click()
    expect(page.locator("#detail-dialog")).to_contain_text("Review onboarding")
    page.keyboard.press("Escape")
    expect(dialog.get_by_label("Required text", exact=True)).to_have_value("pilot")
    for width in (1440, 860, 845, 390, 320):
        fits(width)
    # Edits invalidate the preview. Recheck before saving.
    dialog.get_by_label("Forbidden text", exact=True).fill("finish")
    expect(dialog.locator(".mn-impact")).to_have_count(0)
    dialog.get_by_label("Forbidden text", exact=True).press("Enter")
    expect(scores.last).to_contain_text("33.33%")
    after = page.request.get(api + "health/" + name).json()
    for field in ("policy", "runs", "incident", "history"):
        assert after[field] == before[field]
    dialog.get_by_label("Forbidden text", exact=True).fill("blocked")
    click("Save checks")
    expect(panel.locator(".mn-issue")).to_contain_text("Open incident")
    expect(panel.locator(".mn-reasons")).to_contain_text("Required text missing")
    expect(panel.locator(".mn-dot.mn-breach")).to_have_count(1)
    expect(panel.locator(".mn-evidence")).to_contain_text(runs[1][:8])
    for width in (320, 390, 760, 850, 851, 990, 1100, 1440):
        fits(width)

    page.goto(url + "#home")
    overview = page.get_by_role("region", name="Workspace overview")
    expect(overview.locator(".rf-incident")).to_be_visible()
    expect(overview.locator(".rf-verdict-breach").first).to_be_visible()
    fits(320)
    fits(1440)
    page.keyboard.press("ControlOrMeta+k")
    page.locator("#find-text").fill("incident " + name)
    option = page.get_by_role("option").filter(has_text=name)
    expect(option).to_have_count(1)
    page.keyboard.press("Enter")
    expect(panel.locator(".mn-evidence")).to_contain_text(runs[1][:8])
    click("Compare with passing run")
    expect(dialog.get_by_role("combobox", name="Run A")).to_have_value(runs[0])
    expect(dialog.get_by_role("combobox", name="Run B")).to_have_value(runs[1])
    page.keyboard.press("Escape")
    click("Inspect run")
    expect(dialog).to_contain_text("Review onboarding")
    page.keyboard.press("Escape")
    click("Breaches")
    expect(panel.locator(".mn-row")).to_have_count(1)
    click("Revisions")
    expect(panel.locator(".mn-revision")).to_contain_text("3 requests")
    slider = panel.get_by_role("slider", name="Select request by latency chart")
    expect(slider).to_have_value("1")
    slider.press("End")
    expect(panel.locator(".mn-evidence")).to_contain_text(runs[2][:8])
    link = url + "#monitoring/" + name + "/" + runs[2]
    expect(page).to_have_url(link)
    page.reload()
    expect(panel.locator(".mn-evidence")).to_contain_text(runs[2][:8])
    click("Latest breach")
    expect(slider).to_have_value("1")

    fits(320)
    click("Acknowledge")
    note = dialog.get_by_label("Incident note")
    note.fill("Checking <em>pilot</em> output.")
    fits(320)
    click("Confirm acknowledgement")
    expect(panel.locator(".mn-evidence")).to_contain_text("Incident acknowledged")
    click("Resolve incident")
    click("Confirm resolution")
    expect(note).to_be_visible()
    note.fill("Reviewed the exception.")
    click("Confirm resolution")
    expect(panel.locator(".mn-evidence")).to_contain_text("Incident resolved")
    expect(panel.locator(".mn-identity")).to_contain_text("Healthy")
    expect(panel.locator(".mn-dot.mn-breach")).to_have_count(1)
    click("Activity")
    expect(panel.locator(".mn-rows")).to_contain_text("Checking <em>pilot</em> output.")
    expect(panel.locator(".mn-rows")).to_contain_text("Reviewed the exception.")
    expect(panel.locator(".mn-rows")).to_contain_text("Default checks")
    fits(320)
    click("Create test")
    expect(page).to_have_url(url + "#tests/capture/" + runs[1])
    expect(page.get_by_text("Recorded output", exact=True)).to_be_visible()

    def viewer(route: Route) -> None:
        response = route.fetch()
        data = response.json()
        data["identity"]["role"] = "viewer"
        route.fulfill(response=response, json=data)

    page.route(api + "workflows", viewer)
    page.goto(link)
    page.reload()
    expect(panel.locator(".mn-evidence")).to_contain_text(runs[2][:8])
    click("Try checks")
    expect(dialog.get_by_role("button", name="Save checks")).to_have_count(0)
    dialog.get_by_label("Required text", exact=True).fill("")
    dialog.get_by_label("Forbidden text", exact=True).fill("finish")
    click("Preview impact")
    click("Cleared · 1")
    expect(dialog.locator(".mn-difference")).to_contain_text("Currently resolved")
    expect(dialog.locator(".mn-change")).to_contain_text(runs[1][:8])
    click("Reset draft")
    expect(dialog.get_by_label("Required text", exact=True)).to_have_value("pilot")
    expect(dialog.locator(".mn-impact")).to_have_count(0)
    click("Close")
    for label in ("Edit checks", "Create test", "Schedule run", "Rehearse version"):
        expect(panel.get_by_role("button", name=label)).to_have_count(0)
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
    print("Monitoring checks, evidence, mobile incident triage and viewer access passed.")

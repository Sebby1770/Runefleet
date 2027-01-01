"""Check the full offline demo journey, from a held candidate to a passing new test."""

import json
import sys

from playwright.sync_api import Page, expect, sync_playwright


def check(page: Page, url: str) -> None:
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(10000)

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def get(path: str):
        response = page.request.get(url + "api/" + path)
        assert response.ok
        return response.json()

    catalog = get("deployments")
    held = next(c for c in catalog["candidates"] if c["workflow_version"] == 4)
    fixed = next(c for c in catalog["candidates"] if c["workflow_version"] == 5)
    original = get("deployments/weekly-digest")
    job = next(j for j in get("rehearsals")["rehearsals"] if j["name"] == "Shorter digest")
    assert job["regressions"] == 2
    page.goto(url)
    expect(page.locator(".rf-traffic")).to_have_count(2)
    launches = page.locator(".rf-promotion")
    expect(launches).to_contain_text("Ready")
    expect(launches).to_contain_text("Blocked")
    launches.get_by_role("button").filter(has_text="Blocked").click()
    expect(page).to_have_url(url + "#launches/weekly-digest/" + held["report_id"])
    expect(page.get_by_role("region", name="Launch control")).to_contain_text("2 regressions")
    page.goto(url)
    page.locator(".rf-traffic").filter(has_text="Shorter digest").click()
    expect(page).to_have_url(url + "#rehearsals/" + job["id"])
    click("Create test suite")
    expect(page.locator(".tc-counter")).to_have_text("2 of 8 requests selected")
    click("Select all")
    expect(page.get_by_role("checkbox", checked=True)).to_have_count(8)
    click("Clear selection")
    expect(page.get_by_role("button", name="Open draft")).to_be_disabled()
    click("Regressions only")
    card = page.locator(".tc-included").first
    card.get_by_text("Compare saved outputs").click()
    choices = card.get_by_role("combobox", name="Check source")
    choices.select_option("recorded")
    expect(card.locator(".tc-check")).to_contain_text("Start the pilot.")
    choices.select_option("candidate")
    expect(card.locator(".tc-check")).not_to_contain_text("Start the pilot.")
    choices.select_option("topic")
    for width in (320, 390, 768, 970, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    page.get_by_label("Suite name", exact=True).fill("Protect the pilot topic")
    click("Open draft")
    lab = page.get_by_role("region", name="Workflow tests")
    version = lab.get_by_role("combobox", name="Workflow version")
    expect(version).to_have_value(held["workflow_id"])
    with page.expect_download() as saved:
        click("Export tests")
    suite = json.loads(saved.value.path().read_text(encoding="utf-8"))
    assert len(suite["cases"]) == 2 and suite["name"] == "Protect the pilot topic"
    for case in suite["cases"]:
        assert case["checks"] == [{"node": "digest", "kind": "contains", "value": "pilot"}]
    assert len(get("test-suites?blueprint_id=" + held["blueprint_id"])["suites"]) == 1

    def run(save: bool):
        with page.expect_response("**/studio/api/test-reports", timeout=25000) as response:
            click("Run 2 cases")
            if save:
                click("Save & run tests")
        assert response.value.status == 201
        return response.value.json()

    failed = run(True)
    assert failed["failed"] == 2
    version.select_option(fixed["workflow_id"])
    expect(version).to_have_value(fixed["workflow_id"])
    passed = run(False)
    assert passed["passed"] == 2 and passed["suite_id"] == failed["suite_id"]

    # The original suite passed both candidates. Review traffic next to that evidence.
    for candidate, label in [(held, "Rehearsal on hold"), (fixed, "Rehearsal passed")]:
        page.goto(url + "#deployments/promote/" + candidate["report_id"])
        expect(page.locator(".dp-evidence")).to_contain_text(label)
        promote = page.get_by_role("button", name="Promote version", exact=True)
        if candidate == held:
            expect(promote).to_be_disabled()
            expect(page.locator(".dp-launch")).to_contain_text("Promotion blocked")
            target = page.get_by_label("Deployment target")
            target.select_option("")
            expect(page.get_by_role("button", name="Create endpoint", exact=True)).to_be_enabled()
            target.select_option("weekly-digest")
            expect(page.locator(".dp-evidence")).to_contain_text(label)
            expect(promote).to_be_disabled()
        else:
            expect(promote).to_be_enabled()
        click("Rehearse first")
        expect(page).to_have_url(url + "#rehearsals/new/weekly-digest/" + candidate["workflow_id"])
        expect(
            page.locator('[data-panel="rehearsals"] select').filter(
                has=page.locator("option:checked[value='" + candidate["workflow_id"] + "']")
            )
        ).to_have_count(1)
    page.keyboard.press("ControlOrMeta+k")
    page.locator("#find-text").fill("Rehearsal " + job["id"])
    page.locator("#find-options").get_by_role("option").filter(has_text=job["name"]).click()
    expect(page).to_have_url(url + "#rehearsals/" + job["id"])
    assert get("deployments/weekly-digest") == original
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        check(browser.new_page(viewport={"width": 1440, "height": 960}), sys.argv[1])
        browser.close()
    print("Rehearsal capture, regression replay, repair and deployment review passed.")

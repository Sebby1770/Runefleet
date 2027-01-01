"""Exercise Launch control and its independent reviewer workflow with real Studio APIs."""

import argparse
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import uvicorn
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

from runefleet.studio import create_studio_app
from runefleet.workspace import Identity, StudioSettings


def click(page: Page, name: str):
    page.get_by_role("button", name=name, exact=True).click()


def fits(page: Page, width: int):
    page.set_viewport_size({"width": width, "height": 860})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    for dialog in page.get_by_role("dialog").all():
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth"), width


def post(page, path, data, status=201):
    response = page.request.post(path, data=data)
    assert response.status == status, response.text()
    return response.json()


def seed(page: Page, url: str):
    """Deploy v1, save a v2 report and capture traffic for one passing rehearsal."""
    name = "launch-" + uuid4().hex[:8]
    sample = "Keep the pilot."
    api = url + "api/"
    endpoint = api + "deployments/" + name

    def run(workflow=None):
        data = {"prompt": sample, "request_key": uuid4().hex}
        if workflow:
            data["workflow_id"] = workflow
        job = post(page, api + "runs" if workflow else endpoint + "/runs", data, 202)
        assert page.request.get(api + "runs/" + job["id"] + "/events").ok
        return job["id"]

    def save(operation, **fields):
        return post(
            page,
            api + "blueprints",
            {
                "definition": {
                    "name": name,
                    "nodes": [{"name": "Summary", "id": "summary", "operation": operation}],
                },
                "request_key": uuid4().hex,
                **fields,
            },
        )

    first = save("clean")
    second = save("brief", blueprint_id=first["blueprint_id"], base_version=1)
    suite = post(
        page,
        api + "test-suites",
        {
            "name": "Meeting checks",
            "blueprint_id": first["blueprint_id"],
            "cases": [
                {
                    "name": "Pilot",
                    "prompt": sample,
                    "checks": [{"node": "summary", "kind": "contains", "value": "pilot"}],
                }
            ],
        },
    )

    def report(w):
        return post(
            page,
            api + "test-reports",
            {
                "workflow_id": w["id"],
                "suite_id": suite["id"],
                "suite_version": 1,
                "run_ids": [run(w["id"])],
            },
        )["id"]

    post(
        page,
        endpoint,
        {
            "action": "promote",
            "base_revision": 0,
            "request_key": uuid4().hex,
            "report_id": report(first),
        },
    )
    return (
        name,
        report(second),
        {
            "name": "Pilot traffic",
            "endpoint": name,
            "expected_revision": 1,
            "policy_version": 0,
            "candidate_id": second["id"],
            "run_ids": [run()],
            "request_key": uuid4().hex,
        },
    )


def check(page: Page, url: str):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    panel = page.locator('[data-panel="launches"]')
    dialog = page.get_by_role("dialog")
    name, report, traffic = seed(page, url)
    address = url + "#launches/" + name
    page.goto(address)
    expect(panel.get_by_label("Candidate report")).to_have_value(report)
    expect(panel).to_contain_text("Ready to promote")
    for width in (320, 390, 640, 1024, 1440):
        fits(page, width)
    panel.get_by_role("button", name="Tests 1/1 passed").click()
    expect(panel.locator(".lc-check").first).to_be_focused()
    click(page, "Test report")
    expect(page).to_have_url(url + "#tests/report/" + report)
    page.go_back()
    with page.expect_download() as received:
        click(page, "Download brief")
    assert name in received.value.path().read_text(encoding="utf-8")

    # Changes made in another tab must invalidate this exact confirmation.
    click(page, "Promote v2")
    fits(page, 320)
    rules = url + "api/launches/" + name + "/rules"
    post(
        page,
        rules,
        {
            "require_rehearsal": True,
            "min_samples": 1,
            "require_approval": False,
            "base_version": 0,
            "max_age_hours": None,
            "request_key": uuid4().hex,
        },
    )
    click(page, "Confirm promotion")
    expect(dialog.get_by_role("alert")).not_to_be_empty()
    click(page, "Refresh preflight")
    expect(panel).to_contain_text("Promotion blocked")
    expect(panel.get_by_role("button", name="Promote v2")).to_have_count(0)
    click(page, "Inspect check")
    expect(panel.locator(".lc-check.lc-hold")).to_be_focused()
    click(page, "New rehearsal")
    expect(page).to_have_url(url + "#rehearsals/new/" + name + "/" + traffic["candidate_id"])
    job = post(page, url + "api/rehearsals", traffic, 202)
    until = time.monotonic() + 20
    while page.request.get(url + "api/rehearsals/" + job["id"]).json()["status"] != "completed":
        assert time.monotonic() < until
        time.sleep(0.05)
    page.goto(address + "/" + report)
    click(page, "View rehearsal")
    expect(page).to_have_url(url + "#rehearsals/" + job["id"])
    page.go_back()
    click(page, "Edit rules")
    dialog.get_by_label("Maximum evidence age").fill("24")
    dialog.get_by_label("Require independent approval").check()
    fits(page, 320)
    click(page, "Save rules")
    expect(panel).to_contain_text("Approval required")
    click(page, "Request review")
    dialog.get_by_label("Request note").fill("Check the pilot.")
    click(page, "Submit request")
    expect(panel).to_contain_text("You requested this review")
    expect(panel.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    click(page, "Withdraw request")
    dialog.get_by_label("Decision note").fill("Revising this request.")
    click(page, "Confirm withdrawal")
    expect(panel).to_contain_text("Revising this request.")
    click(page, "History")
    expect(panel).to_contain_text("Updated launch rules · v2")
    expect(panel).to_contain_text("Withdrawn")
    fits(page, 320)
    page.goto(address + "/" + "0" * 32)
    expect(panel).to_contain_text("Report unavailable")
    panel.get_by_label("Candidate report").select_option(report)
    expect(panel).to_contain_text("Approval required")
    assert not errors, errors


@contextmanager
def shared_studio():
    """A disposable workspace with four real principals, isolated from the supplied URL."""
    with TemporaryDirectory() as directory, socket.socket() as sock:
        settings = StudioSettings(
            database=Path(directory) / "studio.db",
            identities={
                role: Identity(user=role.title(), workspace="ops", role=role)
                for role in ("admin", "operator", "approver", "viewer")
            },
        )
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(
            create_studio_app(settings=settings), loop="asyncio", ws="none", log_level="error"
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/studio/"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def check_roles(browser: Browser, url: str):
    errors = []

    def signed_in(role):
        page = browser.new_page(extra_http_headers={"Authorization": "Bearer " + role})
        page.on("pageerror", lambda e: errors.append(str(e)))
        return page

    admin = signed_in("admin")
    operator = signed_in("operator")
    approver = signed_in("approver")
    viewer = signed_in("viewer")
    admin.goto(url + "#launches")
    expect(admin.locator('[data-panel="launches"]')).to_contain_text("No deployments yet")
    name, report, _ = seed(admin, url)
    path = url + "#launches/" + name + "/" + report
    post(
        admin,
        url + "api/launches/" + name + "/rules",
        {
            "base_version": 0,
            "require_approval": True,
            "require_rehearsal": False,
            "max_age_hours": None,
            "min_samples": 1,
            "request_key": uuid4().hex,
        },
    )
    operator.goto(path)
    expect(operator.get_by_role("button", name="Edit rules")).to_have_count(0)
    click(operator, "Request review")
    message = "<b>Ready to ship</b>"
    operator.get_by_label("Request note").fill(message)
    click(operator, "Submit request")
    expect(operator.locator(".lc-proof .lc-discussion")).to_contain_text(message)
    viewer.goto(path)
    expect(viewer.locator(".lc-proof .lc-discussion")).to_contain_text(message)
    for label in (
        "Approve",
        "Reject",
        "Request review",
        "Edit rules",
        "Withdraw request",
        "New rehearsal",
        "Promote v2",
    ):
        expect(viewer.get_by_role("button", name=label, exact=True)).to_have_count(0)
    approver.goto(url + "#launches")
    approver.get_by_role("button", name="Review queue").click()
    approver.get_by_placeholder("Endpoint or requester").fill(name)
    approver.get_by_label("Filter reviews").select_option("pending")
    expect(approver.locator(".lc-event")).to_have_count(1)
    fits(approver, 320)
    click(approver, "Open preflight")
    expect(approver).to_have_url(path)
    click(approver, "Reject")
    approver.get_by_label("Decision note").fill("Please add rationale.")
    click(approver, "Confirm rejection")
    expect(approver.locator(".lc-proof .lc-discussion")).to_contain_text("Please add rationale.")
    operator.reload()
    click(operator, "Request review")
    operator.get_by_label("Request note").fill("Fixes the pilot summary.")
    click(operator, "Submit request")
    expect(operator.locator(".lc-proof .lc-discussion")).to_contain_text("Fixes the pilot summary.")
    approver.reload()
    click(approver, "Approve")
    approver.get_by_label("Decision note").fill("Test evidence confirmed.")
    fits(approver, 320)
    click(approver, "Confirm approval")
    expect(approver.locator(".lc-verdict")).to_contain_text("Ready to promote")
    expect(approver.get_by_role("button", name="Promote v2")).to_have_count(0)
    operator.reload()
    expect(operator.locator(".lc-proof .lc-discussion")).to_contain_text("Test evidence confirmed.")
    endpoint = url + "api/deployments/" + name
    attempts = []

    def lose_once(route: Route):
        if route.request.method != "POST":
            route.continue_()
            return
        attempts.append(route.request.post_data_json)
        response = route.fetch()
        assert response.ok
        if len(attempts) == 1:
            route.abort()
        else:
            route.fulfill(response=response)

    operator.route(endpoint, lose_once)
    click(operator, "Promote v2")
    click(operator, "Confirm promotion")
    expect(operator.get_by_role("dialog").get_by_role("alert")).not_to_be_empty()
    click(operator, "Confirm promotion")
    expect(operator).to_have_url(url + "#deployments/" + name)
    assert len(attempts) == 2 and attempts[0] == attempts[1] and attempts[0]["launch_token"]
    result = operator.request.get(url + "api/launches/" + name).json()
    assert result["deployment"]["revision"] == 2 and result["reviews"][0]["status"] == "applied"
    assert not errors, errors
    for page in (admin, operator, approver, viewer):
        page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(viewport={"width": 1440, "height": 960}), args.url)
        with shared_studio() as shared:
            check_roles(browser, shared)
        browser.close()
    print("Launch checks, independent approval, stale evidence, retries and mobile layouts passed.")

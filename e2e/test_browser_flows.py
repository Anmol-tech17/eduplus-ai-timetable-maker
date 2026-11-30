"""
Browser end-to-end tests for the EduPlus dashboards.

Requires a running backend + static frontend and the seeded demo accounts.
WRITES DATA — see e2e/README.md. Skipped unless E2E_ALLOW_WRITES=1.
"""
from __future__ import annotations

import os
import uuid

import pytest

pytest.importorskip("playwright", reason="pip install -r e2e/requirements.txt")
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:8080")

pytestmark = pytest.mark.skipif(
    os.environ.get("E2E_ALLOW_WRITES") != "1",
    reason="E2E tests write data; set E2E_ALLOW_WRITES=1 (dev/test database only).",
)

ACCOUNTS = {
    "admin":       ("admin@eduplus.demo", "admin123", "admin.html"),
    "coordinator": ("coordinator@eduplus.demo", "coordinator123", "admin.html"),
    "teacher":     ("teacher@eduplus.demo", "teacher123", "teacher.html"),
    "student":     ("student@eduplus.demo", "student123", "student.html"),
}


def _marker() -> str:
    """Unique text so tests never depend on pre-existing rows."""
    return f"e2e-{uuid.uuid4().hex[:8]}"


def _payload(marker: str) -> str:
    # The <img onerror> would set window.__xss if the UI ever rendered it as HTML.
    return f'{marker} <img src=x onerror="window.__xss=1"> please help'


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


class Session:
    """A logged-in browser context that records uncaught JS errors."""

    def __init__(self, browser, role: str):
        email, password, landing = ACCOUNTS[role]
        self.ctx = browser.new_context()
        self.page = self.ctx.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(f"{BASE}/index.html")
        self.page.fill("#email-input", email)
        self.page.fill("#password-input", password)
        self.page.press("#password-input", "Enter")
        self.page.wait_for_url(f"**/{landing}", timeout=15000)
        self.page.wait_for_load_state("networkidle")

    def wait_live(self):
        """Admin/coordinator page: wait until it switched to live request mode."""
        self.page.wait_for_function(
            "document.getElementById('requests-mode-text').innerText.includes('Live requests')",
            timeout=15000,
        )

    def close(self):
        self.ctx.close()


@pytest.fixture
def open_session(browser):
    sessions: list[Session] = []

    def _open(role: str) -> Session:
        s = Session(browser, role)
        sessions.append(s)
        return s

    yield _open
    for s in sessions:
        assert not s.errors, f"Uncaught JS errors: {s.errors}"
        assert s.page.evaluate("window.__xss") is None, "Injected script executed (XSS)!"
        s.close()


# ---------------------------------------------------------------------------
# Teacher requests -> admin/coordinator review -> teacher notification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("reviewer,decision,button,note", [
    ("admin", "approved", "Approve", "Approved - please swap with B2."),
    ("coordinator", "rejected", "Reject", "Lab cannot move this week."),
])
def test_request_review_flow(open_session, reviewer, decision, button, note):
    marker = _marker()
    teacher = open_session("teacher")
    t = teacher.page
    t.evaluate("showPanel('submit-request')")
    t.select_option("#req-type", "reschedule")
    t.select_option("#req-session", "ml-lab-b1")
    t.fill("#req-reason", _payload(marker))
    t.click("#request-form button[type=submit]")
    t.wait_for_selector(".toast-success", timeout=10000)

    t.evaluate("showPanel('my-requests')")
    assert marker in t.inner_text("#my-requests-card")
    assert t.locator("#my-requests-card img").count() == 0

    rev = open_session(reviewer)
    r = rev.page
    rev.wait_live()
    r.evaluate("showPanel('requests')")
    item = r.locator(f"#requests-list .request-item:has-text('{marker}')")
    item.wait_for(timeout=10000)
    assert item.locator("img").count() == 0  # hostile HTML shown as text only
    r.once("dialog", lambda d: d.accept(note))
    item.locator(f"button:has-text('{button}')").click()
    r.wait_for_function(
        "(m) => [...document.querySelectorAll('#requests-list .request-item')]"
        ".some(e => e.innerText.includes(m) && /APPROVED|REJECTED/.test(e.innerText))",
        arg=marker, timeout=10000,
    )

    t.reload()
    t.wait_for_load_state("networkidle")
    t.wait_for_timeout(800)
    badge = t.locator("#nav-notifications .nav-item-badge")
    assert badge.is_visible(), "unread notification badge should be visible"
    t.evaluate("showPanel('notifications')")
    text = t.inner_text("#notifications-card")
    assert decision[:-1] in text.lower() and note in text
    assert not badge.is_visible(), "badge should clear once the panel is opened"


# ---------------------------------------------------------------------------
# Queries: teacher/student ask -> coordinator answers -> asker sees reply
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("role,answerer", [
    ("teacher", "coordinator"),
    ("student", "coordinator"),
    ("student", "admin"),
])
def test_query_answer_flow(open_session, role, answerer):
    marker = _marker()
    reply = f"Reply {marker}: Thursday 10:00, Lab 2."
    asker = open_session(role)
    p = asker.page
    prefix = "tq" if role == "teacher" else "sq"
    panel = "teacher-query" if role == "teacher" else "student-query"
    category = "room" if role == "teacher" else "next-class"

    p.evaluate(f"showPanel('{panel}')")
    p.select_option(f"#{prefix}-category", category)
    p.fill(f"#{prefix}-text", _payload(marker))
    p.click(f"#{prefix}-submit-btn")
    p.wait_for_selector(f"#{prefix}-success:not(.hidden)", timeout=10000)
    hist = f"#{prefix}-history"
    assert marker in p.inner_text(hist)
    assert p.locator(f"{hist} img").count() == 0

    ans = open_session(answerer)
    a = ans.page
    ans.wait_live()
    a.evaluate("showPanel('queries')")
    item = a.locator(f"#queries-list .request-item:has-text('{marker}')")
    item.wait_for(timeout=10000)
    assert item.locator("img").count() == 0
    a.once("dialog", lambda d: d.accept(reply))
    item.locator("button:has-text('Answer')").click()
    a.wait_for_function(
        "(m) => [...document.querySelectorAll('#queries-list .request-item')]"
        ".some(e => e.innerText.includes(m) && e.innerText.includes('ANSWERED'))",
        arg=marker, timeout=10000,
    )

    p.reload()
    p.wait_for_load_state("networkidle")
    p.evaluate(f"showPanel('{panel}')")
    p.wait_for_function(
        "([h, m]) => document.querySelector(h).innerText.includes(m)",
        arg=[hist, reply], timeout=10000,
    )
    assert "Answered" in p.inner_text(hist)


# ---------------------------------------------------------------------------
# Student notices: live feed replaces the demo notices when backend is up
# ---------------------------------------------------------------------------

def test_student_notices_use_live_panel(open_session):
    s = open_session("student")
    p = s.page
    p.wait_for_timeout(1500)
    p.evaluate("showPanel('student-notices')")
    assert p.locator("#student-notices-live").is_visible()
    assert not p.locator("#student-notices-demo").is_visible()

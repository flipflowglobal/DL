"""
DL_SYSTEM/agents/web_agent.py — Legacy Playwright browser agent (v1).

Superseded by web_agent_v2.py which adds human-delay helpers, a browser
context with realistic user-agent, and network-idle waits.
"""

from __future__ import annotations

try:
    from playwright.sync_api import sync_playwright
    _PLAYWRIGHT = True
except ImportError:
    _PLAYWRIGHT = False


class WebAgent:
    def __init__(self):
        if not _PLAYWRIGHT:
            raise RuntimeError(
                "playwright is not installed. "
                "Run: pip install playwright && playwright install chromium"
            )
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(headless=True)
            self.page = self.browser.new_page()
        except BaseException:
            self.pw.stop()
            raise

    def goto(self, url):
        self.page.goto(url)

    def login(self, email, password):
        self.page.fill("input[type=email]", email)
        self.page.fill("input[type=password]", password)
        self.page.click("button[type=submit]")

    def click(self, selector):
        self.page.click(selector)

    def close(self):
        try:
            self.browser.close()
        finally:
            self.pw.stop()

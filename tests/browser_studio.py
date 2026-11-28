"""Optional end-to-end UI exercise. Run with Python Playwright and a Chromium installation."""

import argparse
import sys
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.fixture import SOURCE, create_fixture
from linkgent import git, native
from linkgent.core import Core
from linkgent.studio import Studio
from tests.test_studio import FIX, offline_provider, stalled_download


def exercise(executable, screenshots=None):
    with tempfile.TemporaryDirectory(prefix="Linkgent browser ") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        repo = root / "测试 仓库"
        base = create_fixture(repo)
        stack.enter_context(offline_provider(root))
        stack.enter_context(
            patch.object(native, "antigravity_path", return_value=str(root / "official-client-fixture"))
        )
        opened = stack.enter_context(patch.object(native, "open_antigravity"))
        core = Core(root / "private")
        stack.callback(core.s.db.close)
        studio = Studio(core)
        stack.callback(studio.close)
        urls = []
        studio.accounts.opener = urls.append
        stop = threading.Event()

        def pump():
            while not stop.wait(0.1):
                core.pump()

        pump_thread = threading.Thread(target=pump, daemon=True)
        pump_thread.start()
        stack.callback(pump_thread.join, 3)
        stack.callback(stop.set)
        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch(executable_path=executable)
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1400, "height": 950}, device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(studio.launch_url())
        expect(page.locator("#serverStatus")).to_have_text("本机服务在线")
        expect(page.locator("#miniCodex")).to_have_text("待登录")
        assert "#session" not in page.url
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshots / "home.png"))
        page.locator("#navAccounts").click()
        with (
            patch.object(native, "codex_executable", return_value=None),
            patch.object(native, "_download_worker", stalled_download),
        ):
            page.locator("#refresh").click()
            expect(page.locator("#codexStatus")).to_have_text("未找到运行程序")
            page.get_by_role("button", name="下载独立 Codex（约 200 MB）").click()
            expect(page.locator("#installProgress")).to_have_attribute("value", "12", timeout=15000)
            page.get_by_role("button", name="停止下载").click()
            expect(page.locator("#codexDetail")).to_contain_text("下载已停止")
            assert not list((core.root / "tools").iterdir())
        page.locator("#refresh").click()
        expect(page.locator("#codexStatus")).to_have_text("待登录")
        page.locator("#codexConnect").click()
        expect(page.locator("#codexStatus")).to_have_text("已登录", timeout=15000)
        assert urls == ["https://auth.openai.com/fixture"]
        page.locator("#agConnect").click()
        page.locator("#agConfirm").click()
        expect(page.locator("#agStatus")).to_have_text("用户已确认")
        page.locator("#backHome").click()
        expect(page.get_by_role("combobox", name="选择模型")).to_have_value("fixture-primary")
        expect(page.locator("#model option")).to_have_count(2)
        if screenshots:
            page.screenshot(path=str(screenshots / "home.png"))
        for number, prompt in enumerate(("帮我整理今天的开发计划", "把第一项拆成两个步骤"), 1):
            if number == 2:
                page.locator("#model").select_option("fixture-fast")
            page.locator("#prompt").fill(prompt)
            page.locator("#prompt").press("Enter")
            expect(page.locator(".message.agent").nth(number - 1)).to_contain_text("收到：" + prompt)
            expect(page.locator("#prompt")).to_be_enabled()
        page.reload()
        expect(page.locator(".message.agent")).to_have_count(2)
        expect(page.locator("#model")).to_have_value("fixture-fast")
        expect(page.locator(".message.agent").last).to_contain_text("fixture-fast")
        assert page.locator("#composer").bounding_box()["y"] > page.viewport_size["height"] * 0.65
        page.locator("#prompt").fill("换行")
        page.locator("#prompt").press("Shift+Enter")
        assert page.locator("#prompt").input_value() == "换行\n"
        page.locator("#prompt").dispatch_event("keydown", {"key": "Enter", "isComposing": True})
        expect(page.locator(".message.agent")).to_have_count(2)
        page.locator("#model").select_option("fixture-primary")
        page.locator("#prompt").fill("暂停测试")
        page.locator("#prompt").press("Enter")
        expect(page.locator("#stopChat")).to_be_visible()
        expect(page.locator("#model")).to_be_disabled()
        page.locator("#prompt").fill("请按优先级排序")
        page.get_by_role("button", name="向当前回复补充说明").click()
        expect(page.locator(".message.agent").last).to_contain_text("已补充：请按优先级排序")
        assert (root / "turn-models").read_text().splitlines() == [
            "fixture-primary",
            "fixture-fast",
            "fixture-primary",
        ]
        if screenshots:
            page.screenshot(path=str(screenshots / "chat.png"))
        page.set_viewport_size({"width": 390, "height": 844})
        page.emulate_media(color_scheme="dark")
        expect(page.locator("#prompt")).to_be_in_viewport()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if screenshots:
            page.screenshot(path=str(screenshots / "mobile-chat.png"), animations="disabled")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1400, "height": 950})
        page.locator("#newWork").click()
        page.locator("#modeTask").click()
        page.locator("#repoPath").fill(str(repo))
        page.locator("#loadRepo").click()
        expect(page.locator("#repoBaseline")).to_contain_text(base[:12])
        page.locator("#agent").select_option("antigravity-interactive")
        expect(page.locator("#modelControl")).to_be_hidden()
        expect(page.locator("#externalModel")).to_be_visible()
        page.locator("#prompt").fill("修复事件查询的边界和排序")
        page.locator("#send").click()
        expect(page.locator("#handoffCard")).to_be_visible(timeout=15000)
        work = Path(page.locator("#handoffPath").inner_text())
        assert opened.call_args.args[1] == str(work)
        (work / SOURCE).write_text(FIX)
        page.locator("#preview").click()
        expect(page.get_by_role("dialog")).to_contain_text(SOURCE)
        page.get_by_role("button", name="交回并验收").click()
        page.get_by_role("button", name="审查候选改动").click(timeout=15000)
        expect(page.get_by_role("dialog")).to_contain_text("ORDER BY")
        page.get_by_role("button", name="批准此候选").click()
        expect(page.locator("#taskState")).to_have_text("已完成", timeout=15000)
        assert git.sha(repo, "HEAD") == base and git.ref_head(repo) != base
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#menu").click()
        page.locator("#newWork").click()
        expect(page.locator("#home")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if screenshots:
            page.screenshot(path=str(screenshots / "mobile.png"))
        assert not errors, errors
        print(
            "Browser passed: model switching, restored conversation, IME and multiline input, native steering, "
            "mobile dark mode, stop download, repository handoff and approval."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium", help="Path to an installed Chromium browser")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    exercise(args.chromium, args.screenshots)

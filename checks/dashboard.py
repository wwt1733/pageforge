"""Browser acceptance with a temporary database and synthetic, in-memory uploads."""

import io
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright
from reportlab.pdfgen.canvas import Canvas

from pageforge.api import create_app
from pageforge.settings import Settings

from .server import serve


def pdf():
    output = io.BytesIO()
    c = Canvas(output)
    for i in range(1, 5):
        c.drawString(48, 760, f"Inspection row {i}")
        c.showPage()
    c.save()
    return output.getvalue()


def sheet():
    book = Workbook()
    book.active.append(["SKU", "Area", "Verified"])
    book.active.append(["WH-017", "B07", True])
    book.create_sheet("April").append(["No pending packages"])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def ui(p, base, keys):
    path = Path(os.getenv("PREVIEW", "runs/preview.png"))
    path.parent.mkdir(exist_ok=True, parents=True)
    issues = []
    tab = p.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    tab.on("pageerror", lambda e: issues.append(str(e)))
    tab.on(
        "response",
        lambda r: issues.append(f"{r.status} {r.url}") if r.status >= 400 and r.status != 401 else None,
    )
    tab.goto(base)
    tab.locator("#secret").fill(keys[0])
    tab.locator("#access button[type=submit]").click()
    expect(tab.locator("#live")).to_contain_text("在线")
    tab.locator("#files").set_input_files(
        [
            {
                "name": "到货验收表.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "buffer": sheet(),
            },
            {"name": "设备巡检单.pdf", "mimeType": "application/pdf", "buffer": pdf()},
        ]
    )
    expect(tab.locator(".job")).to_have_count(2)
    expect(tab.locator(".job").filter(has_text="已完成")).to_have_count(2, timeout=30000)
    tab.locator("#example").click()
    expect(tab.locator(".sheet pre")).to_contain_text("青禾", timeout=20000)
    expect(tab.locator(".job")).to_have_count(3)
    assert tab.evaluate("document.body.scrollWidth<=innerWidth")
    tab.screenshot(path=path, full_page=True, animations="disabled")
    tab.locator("#next").click()
    expect(tab.locator(".sheet pre")).to_contain_text("复核清单")
    tab.locator("#log").click()
    expect(tab.locator(".entry")).to_have_count(3)
    tab.locator("#result").click()
    with tab.expect_download() as info:
        tab.locator("#download").click()
    data = info.value.path().read_text("utf8")
    assert all(s in data for s in ("青禾", "复核清单", "附录"))
    tab.set_viewport_size({"width": 390, "height": 844})
    tab.locator(".job").filter(has_text="巡检").click()
    expect(tab.locator(".sheet pre")).to_contain_text("Inspection row 1")
    tab.locator("#next").click()
    expect(tab.locator(".sheet pre")).to_contain_text("Inspection row 2")
    assert tab.evaluate("document.body.scrollWidth<=innerWidth")
    tab.locator("#login").click()
    tab.locator("#secret").fill(keys[1])
    tab.locator("#access button[type=submit]").click()
    expect(tab.locator(".job")).to_have_count(0)
    expect(tab.locator("body")).not_to_contain_text("巡检")
    expect(tab.locator("body")).not_to_contain_text("Inspection row")
    assert not issues, issues
    tab.close()
    print("OK two tenants, XLSX, PDF, TXT, paging, activity, Markdown, desktop and mobile")


def main():
    keys = [token_hex(18), token_hex(18)]
    with TemporaryDirectory() as root, sync_playwright() as browser:
        settings = Settings(Path(root), keys=f"ops={keys[0]},qa={keys[1]}")
        with serve(create_app(settings)) as base:
            p = browser.chromium.launch(headless=True, channel=os.getenv("BROWSER_CHANNEL"))
            try:
                ui(p, base, keys)
            finally:
                p.close()


if __name__ == "__main__":
    main()

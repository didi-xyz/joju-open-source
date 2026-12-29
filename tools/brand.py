"""Rebuild the website images from the original SVGs using Chromium."""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "app" / "static" / "brand"
PINE = "#06463f"


def inner(svg):
    return svg.split("<title>joju</title>", 1)[1].split("</svg>")[0]


def build(page):
    logo = (BRAND / "joju.svg").read_text(encoding="utf-8")
    icon = (BRAND / "icon.svg").read_text(encoding="utf-8")
    card = (ROOT / "tools" / "share.svg").read_text(encoding="utf-8")
    card = card.replace("<!-- wordmark -->", f'<g fill="{PINE}">{inner(logo)}</g>')
    card = card.replace("<!-- icon -->", inner(icon))

    def render(svg, width, height):
        page.set_viewport_size({"width": width, "height": height})
        page.set_content('<style>body{margin:0}svg{width:100%;height:100%}</style>' + svg)
        return page.screenshot(omit_background=True)

    square = icon.replace('rx="24"', 'rx="0"')
    (BRAND / "apple-touch-icon.png").write_bytes(render(square, 180, 180))
    (BRAND / "favicon-32.png").write_bytes(render(icon, 32, 32))
    (BRAND / "share.png").write_bytes(render(card, 1200, 630))
    (BRAND / "joju.png").write_bytes(render(logo, 1680, 832))
    (BRAND / "joju-light.svg").write_text(logo.replace(PINE, "#ffffff"), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    with sync_playwright() as engine:
        chrome = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
        browser = engine.chromium.launch(channel="chrome" if chrome.is_file() else None)
        build(browser.new_page())
        browser.close()

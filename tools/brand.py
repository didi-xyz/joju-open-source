"""Export joju's vector assets to web, home screen and downloadable files.

Only needed when changing the original SVGs. Run with the dev requirements.
"""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "app" / "static" / "brand"
PINE, CORAL = "#06463f", "#ff6544"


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

    with ZipFile(BRAND / "joju-brand.zip", "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Readme.txt", (
            "joju  /  joju.ch\n\n"
            "Use joju on light backgrounds and joju-light on dark backgrounds.\n"
            "Use the one-color versions for stamps and single-ink printing.\n"
            "The SVGs scale without fonts. The PNG wordmarks have transparent backgrounds.\n"
            "Use joju.png for your own invoice logo and joju-avatar.png on social profiles.\n\n"
            f"Pine  {PINE.upper()}\nCoral {CORAL.upper()}\nMist  #E9F2E9\n"
        ))
        for name, source in {
            "joju": logo,
            "joju-light": logo.replace(PINE, "#ffffff"),
            "joju-black": logo.replace(PINE, "#000000").replace(CORAL, "#000000"),
            "joju-white": logo.replace(PINE, "#ffffff").replace(CORAL, "#ffffff"),
        }.items():
            png = render(source, 1680, 832)
            archive.writestr(f"{name}.svg", source)
            archive.writestr(f"{name}.png", png)
            if name == "joju":
                (BRAND / "joju.png").write_bytes(png)
        archive.writestr("joju-icon.svg", icon)
        archive.writestr("joju-icon.png", render(icon, 1024, 1024))
        archive.writestr("joju-avatar.png", render(square, 1024, 1024))
        archive.writestr("joju-share.svg", card)
        for name in ("apple-touch-icon.png", "favicon-32.png", "share.png"):
            archive.write(BRAND / name, name)


if __name__ == "__main__":
    with sync_playwright() as engine:
        chrome = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
        browser = engine.chromium.launch(channel="chrome" if chrome.is_file() else None)
        build(browser.new_page())
        browser.close()

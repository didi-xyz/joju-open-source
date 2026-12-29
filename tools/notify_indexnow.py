"""Preview or submit changed public pages after a successful joju.ch deployment."""
import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.discovery import INDEXNOW_KEY, ORIGIN, PUBLIC_PAGES, public_urls  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", choices=list(PUBLIC_PAGES.values()),
                        help="Only pages changed in this release, in all supported languages")
    parser.add_argument("--submit", action="store_true", help="Notify IndexNow once")
    args = parser.parse_args()
    urls = public_urls(args.paths)
    if not args.submit:
        print(*urls, sep="\n")
        return

    # Check ownership and the deployed allowlist. Never submit URLs from request
    # logs, external links, workspace data, or a remote sitemap.
    for path in (f"/{INDEXNOW_KEY}.txt", "/sitemap.xml"):
        with urlopen(ORIGIN + path, timeout=15) as response:
            if response.geturl() != ORIGIN + path:
                raise SystemExit("Unexpected redirect from the production site")
            body = response.read(128 * 1024).decode("utf-8")
            if path.endswith(".txt") and body.strip() != INDEXNOW_KEY:
                raise SystemExit("IndexNow ownership file is missing or outdated")
            if path.endswith(".xml") and not all(f"<loc>{url}</loc>" in body for url in urls):
                raise SystemExit("Production sitemap does not contain all selected URLs")

    payload = {"host": "joju.ch", "key": INDEXNOW_KEY, "urlList": urls}
    req = Request("https://api.indexnow.org/indexnow", data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urlopen(req, timeout=25) as response:
            if response.status not in (200, 202) or response.geturl() != req.full_url:
                raise SystemExit(f"Unexpected IndexNow response {response.status}")
            print(f"IndexNow received {len(urls)} URLs (HTTP {response.status}).")
            if response.status == 202:
                print("Ownership validation is pending.")
    except HTTPError as error:
        raise SystemExit(f"IndexNow returned HTTP {error.code}") from error


if __name__ == "__main__":
    main()

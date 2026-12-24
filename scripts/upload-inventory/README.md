# Upload inventory

Find upload controls reachable in a logged-out Chromium session. The script visits pages, inspects their rendered DOM, and writes a result for each URL it attempts.

## Setup

Requires Python 3.10 or later. Run these commands from the repository root.

```sh
cd scripts/upload-inventory
python -m pip install -r requirements.txt
python -m playwright install chromium
```

If Playwright’s Chromium is unavailable, the script looks for `chromium` or `chromium-browser` on your path. Use `--chromium /usr/bin/chromium` to choose a specific executable.

## Run a scan

| Scope | Command |
| --- | --- |
| One URL | `python upload_inventory.py --url https://support.example.com/contact` |
| One URL and linked pages | `python upload_inventory.py --url https://support.example.com/ --crawl` |
| A list of domains, one page each | `python upload_inventory.py --domains-file domains.txt` |
| A list of domains and their linked pages | `python upload_inventory.py --domains-file domains.txt --crawl` |

List one hostname or URL per line. A hostname starts at its HTTPS home page. A full URL can specify a starting path, scheme, or port. Blank lines and lines starting with `#` are allowed.

Crawling follows links breadth-first, up to two hops and 30 page visits per starting URL by default. The starting page is depth zero. Two hops cover a common path from a home page to a section and then to an intake form. Use `--depth` or `--max-pages` to change the limits. Each crawl stays on its starting hostname and port, with standard HTTP and HTTPS ports treated as equivalent. Enter the canonical hostname explicitly when a site redirects between hostnames such as `example.com` and `www.example.com`. Normal page assets can still load from CDNs and other hosts.

Use `--screenshots --out-dir /path/to/reports` to save one full-page PNG per upload hit. Each run creates a directory with `report.html`, `report.json`, and, when enabled, a `screenshots/` directory. The HTML report links to the PNGs. The JSON includes the requested URL, final URL, HTTP status, source page, crawl depth, evidence, and any errors or crawl limits.

## Read the results

- **Upload control** means the browser found an enabled file input with a visible control or label.
- **Possible upload control** includes hidden or disabled file inputs, multipart forms, visible text suggesting upload, drop, or paste, and inline references to file-picking or file-handling APIs. Review the evidence to confirm how the control is used.
- **Sign-in required**, **likely sign-in**, and **access denied** report explicit HTTP status or a sign-in heuristic. Scan errors and blocked redirects have their own results.

The scan uses a fresh browser context for each page. It follows ordinary links and inspects in-scope frames and open shadow roots. It stays at the page-load stage, with no button clicks, file selection, or form submission. Non-read HTTP methods, WebSockets, service workers, and document downloads are blocked or disabled.

Controls that appear only after an interaction can be missed, as can controls inside out-of-scope embeds or closed shadow roots and file-handling code with no DOM clue. Slow-rendering pages may need a longer wait through `--settle-ms`. Run from a network where your organization’s SSO does not automatically sign visitors in if you need to measure public reachability. The reports inventory upload UI. Server-side anonymous upload acceptance requires a separate check.

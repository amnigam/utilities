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

## Command-line help

Run the examples from `scripts/upload-inventory/`. Choose exactly one input flag, `--url` or `--domains-file`. To show the help in your terminal, run `python upload_inventory.py --help`.

| Option | Default | What it does |
| --- | --- | --- |
| `--url URL` | One input required | Starts at an explicit `http://` or `https://` URL. |
| `--domains-file FILE` | One input required | Reads one hostname or URL per line from a text file. |
| `--crawl` | Off | Follows links within each starting hostname and port. With crawling off, the script checks only the starting page for each entry. |
| `--depth N` | `2` | Sets the maximum number of link hops when crawling. `0` checks the starting page only, even with `--crawl`. |
| `--max-pages N` | `30` | Caps page visits per starting URL, including the starting page. The minimum is `1`. |
| `--screenshots` | Off | Saves a full-page PNG for each page flagged as `upload_control` or `possible_upload_control`. |
| `--out-dir DIR` | `upload-reports` in the current directory | Sets the parent directory for the timestamped run folder. |
| `--timeout-ms N` | `15000` | Sets the time limit in milliseconds for each navigation to reach DOM ready and for each screenshot capture. The minimum is `1`. |
| `--settle-ms N` | `750` | Waits this many milliseconds after the DOM is ready before inspecting it. Increase it for late-rendered controls or set it to `0` to skip the extra wait. |
| `--delay-ms N` | `250` | Pauses this many milliseconds between page visits, including between starting URLs in a list. Set it to `0` to skip the pause. |
| `--chromium FILE` | Automatic browser selection | Uses a specific Chromium executable. Automatic selection tries Playwright's Chromium first, then `chromium` or `chromium-browser` on your executable search path. |
| `-h`, `--help` | On request | Prints the command-line help and exits. |

For a batch scan, save your starting hosts or URLs in `domains.txt`.

```text
# Starting points for the scan
support.example.com
https://careers.example.com/apply
```

This command crawls the list with custom limits, saves screenshots, and uses an explicitly selected Chromium executable.

```sh
python upload_inventory.py \
  --domains-file domains.txt \
  --crawl --depth 2 --max-pages 20 \
  --screenshots --out-dir ./upload-reports \
  --timeout-ms 20000 --settle-ms 1500 --delay-ms 500 \
  --chromium /usr/bin/chromium
```

For one starting page, replace `--domains-file domains.txt` with `--url https://support.example.com/contact`. Omit `--crawl` for a single-page check, and omit `--chromium` to use automatic browser selection.

Each run prints its output directory and writes `report.html`, `report.json`, and, when enabled, a `screenshots/` directory. The HTML report links to the PNGs. The JSON includes the requested URL, final URL, HTTP status, source page, crawl depth, evidence, and any errors or crawl limits.

## Result types

Each URL gets one primary status. The table uses the exact values from `report.json`. The HTML report displays those same labels with spaces.

| Status | Definition |
| --- | --- |
| `upload_control` | An enabled file input was visible or had a visible associated label. |
| `possible_upload_control` | The page had a clue such as a hidden or disabled file input, a multipart form, upload or drop-zone text, or an inline reference to a file picker or file-handling API. |
| `no_upload_signal` | The scanner inspected the rendered page and found no upload signals. |
| `sign_in_required` | The server returned HTTP `401 Unauthorized`. |
| `likely_sign_in` | The scanner recognized a sign-in URL or page pattern. This can occur with an HTTP `200` response or a blocked redirect to a sign-in URL. |
| `access_denied` | The server returned HTTP `403 Forbidden`. |
| `navigation_blocked` | The scanner blocked a navigation under its scope or request rules, for example a redirect to a different hostname. |
| `http_error` | The server returned another HTTP error, such as `404 Not Found` or `500 Internal Server Error`. |
| `scan_error` | The browser encountered a scan error, such as a navigation timeout. |
| `inspection_incomplete` | A frame inspection failed and the scanner found no upload signals in the content it could inspect. |
| `non_html` | The scanner had no eligible HTML document to inspect, for example when the URL returned JSON. |

## How to read a report

1. **Check coverage first.** Use the seed URL, link depth, and page limit to see what the crawl could reach. The `crawl_limits` section lists seeds that hit the page cap with discovered URLs still queued.
2. **Check where the browser landed.** Compare the requested URL, final URL, and HTTP status. For `likely_sign_in`, check the destination or page title before treating the page as gated. For a blocked navigation, check the blocked destination and scan its canonical hostname directly if that hostname is in scope.
3. **Review upload evidence.** Start with `upload_control` to locate the file input or its label. For `possible_upload_control`, check the evidence and any screenshot to see whether the clue belongs to a usable control. The frame URL helps locate controls embedded in the page.
4. **Follow up on gaps.** Read the error notes for `scan_error` and `inspection_incomplete`. A longer `--settle-ms` can help with late-rendering controls. Treat `no_upload_signal` as an observation about the rendered page during that scan.

## Scan coverage

The scan uses a fresh browser context for each page. It follows ordinary links and inspects in-scope frames and open shadow roots. It stays at the page-load stage, with no button clicks, file selection, or form submission. Non-read HTTP methods, WebSockets, service workers, and document downloads are blocked or disabled.

Controls that appear only after an interaction can be missed, as can controls inside out-of-scope embeds or closed shadow roots and file-handling code with no DOM clue. Slow-rendering pages may need a longer wait through `--settle-ms`. Run from a network where your organization’s SSO does not automatically sign visitors in if you need to measure public reachability. The reports inventory upload UI. Server-side anonymous upload acceptance requires a separate check.

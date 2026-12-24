#!/usr/bin/env python3
"""Inventory upload controls on pages reachable in a fresh browser context."""

import argparse
from collections import Counter, deque
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
from shutil import which
import sys
from tempfile import mkdtemp
import time
from urllib.parse import urlsplit, urlunsplit

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    sys.exit("Install Playwright with: python -m pip install 'playwright>=1.48,<2'")


READ_METHODS = {"GET", "HEAD", "OPTIONS"}
AUTH_PATH = re.compile(
    r"/(?:login|log-in|signin|sign-in|sso|oauth2?/(?:authorize|login)|"
    r"openid-connect/auth|saml(?:2)?/(?:login|sso))(?:[/.;]|$)", re.I
)
AUTH_HEADING = re.compile(r"^(?:please\s+)?(?:log\s*in|sign\s*in|authentication required)\b", re.I)
SESSION_ACTION = re.compile(r"(?:^|/)(?:sign-?out|log-?out|logoff|end-session)(?:[/.;]|$)", re.I)

# Collect signals already present in the rendered DOM, including open shadow roots.
INSPECT = r"""(collectLinks) => {
    const evidence = [];
    const links = [];
    const authHeadings = [];
    let visiblePassword = false;
    const visible = (el) => Boolean(el.getClientRects().length) &&
        getComputedStyle(el).visibility === "visible" &&
        getComputedStyle(el).opacity !== "0";
    const summarize = (s) => (s || "").replace(/\s+/g, " ").trim().slice(0, 200);
    const accessibleText = (el) => {
        const labelledBy = (el.getAttribute("aria-labelledby") || "").split(/\s+/)
            .map((id) => el.getRootNode().getElementById(id)?.textContent || "").join(" ");
        return summarize(labelledBy) || summarize(el.getAttribute("aria-label")) ||
            summarize(el.innerText || el.value || el.getAttribute("title"));
    };
    const uploadControl = /\bupload(?:s|ing)?\b|\b(?:choose|select|browse|attach)\s+(?:(?:an?|your|the|one or more)\s+)?(?:file|image|photo|document|attachment)s?\b/i;
    const dropOrPaste = /\b(?:drag(?:\s*(?:and|&)\s*drop)?|drop|paste)\s+(?:(?:an?|your|the)\s+)?(?:file|image|photo|document|attachment)s?\b|\b(?:drag and drop|drag & drop|drop here|paste here|dropzone)\b/i;
    const fileAPIs = [
        [/\bshowOpenFilePicker\s*\(/, "showOpenFilePicker()"],
        [/\bdataTransfer\s*\.\s*files\b/, "dataTransfer.files"],
        [/\bclipboardData\s*\.\s*files\b/, "clipboardData.files"],
    ];
    const seen = new Set();
    const add = (signal) => {
        if (evidence.length >= 60 && signal.confidence !== "strong") return;
        const key = JSON.stringify(signal);
        if (!seen.has(key)) {
            seen.add(key);
            evidence.push(signal);
        }
    };
    function inspect(root) {
        for (const el of root.querySelectorAll("*")) {
            const text = () => accessibleText(el);
            if (collectLinks && el.matches("a[href], area[href]") &&
                    !el.hasAttribute("download") && typeof el.href === "string") {
                links.push(el.href);
            }
            if (el.matches("input[type=file]")) {
                const labels = Array.from(el.labels || []);
                const label = summarize(labels.map((label) => label.textContent).join(" ")) || text();
                const controlVisible = visible(el) || labels.some(visible);
                const enabled = !el.matches(":disabled") &&
                    !el.closest('[inert], [aria-disabled="true"]') &&
                    !labels.some((label) => label.closest('[inert], [aria-disabled="true"]'));
                add({
                    kind: "file_input", confidence: controlVisible && enabled ? "strong" : "possible",
                    evidence: label || summarize(el.getAttribute("name")) || "File input",
                    id: summarize(el.id), visible: controlVisible, enabled,
                    accept: summarize(el.getAttribute("accept")), multiple: el.multiple,
                    formAction: el.form?.action || null
                });
            } else if (el.matches('form[enctype="multipart/form-data" i]')) {
                add({kind: "multipart_form", confidence: "possible",
                    evidence: "Form declares multipart/form-data", formAction: el.action});
            } else if (el.matches("input[type=password]") && visible(el)) {
                visiblePassword = true;
            }
            if (el.matches('script:not([src]):is(:not([type]), [type="module"], [type="text/javascript"], [type="application/javascript"]), [ondrop], [onpaste], [onclick]')) {
                const source = el.matches("script") ? el.textContent :
                    [el.getAttribute("ondrop"), el.getAttribute("onpaste"), el.getAttribute("onclick")].join(" ");
                for (const [pattern, name] of fileAPIs) {
                    if (pattern.test(source)) {
                        add({kind: "inline_file_api", confidence: "possible", evidence: name});
                    }
                }
            }
            if (el.matches("h1, h2, [role=heading]") && visible(el)) {
                authHeadings.push(text());
            }
            if (el.matches("button, label, input[type=button], input[type=submit], [role=button], a")) {
                const label = text();
                if (label && uploadControl.test(label) && visible(el)) {
                    add({kind: "upload_control_text", confidence: "possible", evidence: label});
                }
            }
            if (el.matches("div, section, p, span, label, [role=button], [aria-label]") &&
                    (el.childElementCount === 0 || el.hasAttribute("aria-label"))) {
                const label = text();
                if (label && dropOrPaste.test(label) && visible(el)) {
                    add({kind: "drop_or_paste_text", confidence: "possible", evidence: label});
                }
            }
            if (el.shadowRoot) inspect(el.shadowRoot);
        }
    }
    inspect(document);
    return {title: summarize(document.title), authHeadings, visiblePassword, evidence, links};
}"""


def normalize_url(value, *, allow_bare=False):
    if allow_bare and "://" not in value:
        value = "https://" + value
    if re.search(r"[\x00-\x20\x7f\\]", value):
        raise ValueError("URL contains whitespace, a control character, or a backslash")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("expected an HTTP or HTTPS URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("credentials in a URL are unsupported")
    hostname = parts.hostname.encode("idna").decode("ascii").lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = parts.port
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        hostname = f"{hostname}:{port}"
    fragment = parts.fragment if parts.fragment.startswith(("/", "!/")) else ""
    return urlunsplit((parts.scheme, hostname, parts.path or "/", parts.query, fragment))


def same_host(url, seed):
    try:
        return urlsplit(normalize_url(url)).netloc == urlsplit(seed).netloc
    except (ValueError, UnicodeError):
        return False


def page_links(raw_links, seed):
    for raw_link in raw_links:
        try:
            url = normalize_url(raw_link)
        except (ValueError, UnicodeError):
            continue
        if same_host(url, seed) and not SESSION_ACTION.search(urlsplit(url).path):
            yield url


def auth_path(url):
    return bool(url and AUTH_PATH.search(urlsplit(url).path))


def frame_in_scope(frame, seed):
    while frame and frame.url in {"about:blank", "about:srcdoc"}:
        frame = frame.parent_frame
    return bool(frame and same_host(frame.url, seed))


def guard_browser(context, page, seed, navigation):
    def allowed(url, method, is_document):
        return (
            method in READ_METHODS
            and (not is_document or same_host(url, seed))
            and (not is_document or not SESSION_ACTION.search(urlsplit(url).path))
        )

    def guard_request(route):
        request = route.request
        is_document = request.is_navigation_request()
        if is_document:
            try:
                if request.frame.page != page:
                    route.abort("blockedbyclient")
                    return
            except PlaywrightError:
                # The initial request of an unsolicited popup can precede its frame.
                route.abort("blockedbyclient")
                return
        if allowed(request.url, request.method, is_document):
            route.continue_()
        else:
            route.abort("blockedbyclient")

    context.route("**/*", guard_request)
    context.route_web_socket("**/*", lambda socket: socket.close())
    # Chromium's document interception also sees each hop in redirect chains.
    cdp = context.new_cdp_session(page)
    root_frame = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]

    def guard_document(event):
        request = event["request"]
        request_id = event["requestId"]
        if allowed(request["url"], request["method"], True):
            cdp.send("Fetch.continueRequest", {"requestId": request_id})
            return
        if event["frameId"] == root_frame:
            navigation["blocked_url"] = request["url"]
        cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})

    cdp.on("Fetch.requestPaused", guard_document)
    cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]})


def classify(row, likely_auth):
    if row["blocked_url"]:
        return "likely_sign_in" if auth_path(row["blocked_url"]) else "navigation_blocked"
    if row["http_status"] == 401:
        return "sign_in_required"
    if row["http_status"] == 403:
        return "access_denied"
    if row["http_status"] is not None and row["http_status"] >= 400:
        return "http_error"
    if row["error"]:
        return "scan_error"
    if likely_auth:
        return "likely_sign_in"
    if any(item["confidence"] == "strong" for item in row["evidence"]):
        return "upload_control"
    if row["evidence"]:
        return "possible_upload_control"
    if row["inspection_errors"]:
        return "inspection_incomplete"
    return "no_upload_signal" if row["document_inspected"] else "non_html"


def inspect_page(browser, job, args, run_dir, sequence):
    row = {
        **job, "final_url": None, "http_status": None, "title": None, "status": None,
        "blocked_url": None, "error": None, "inspection_errors": [],
        "document_inspected": False, "evidence": [], "screenshot": None, "screenshot_error": None,
    }
    links = []
    last_document = {}
    likely_auth = False
    context = browser.new_context(accept_downloads=False, service_workers="block")
    try:
        page = context.new_page()

        def remember_response(response):
            request = response.request
            if request.is_navigation_request() and request.frame == page.main_frame:
                last_document.update(
                    url=response.url, status=response.status,
                    content_type=response.headers.get("content-type", "").split(";", 1)[0].lower(),
                )

        page.on("response", remember_response)
        guard_browser(context, page, job["seed"], row)
        try:
            page.goto(job["url"], wait_until="domcontentloaded", timeout=args.timeout_ms)
            page.wait_for_timeout(args.settle_ms)
        except PlaywrightError as exc:
            if not row["blocked_url"]:
                row["error"] = str(exc).splitlines()[0]
        row["final_url"] = page.url if same_host(page.url, job["seed"]) else last_document.get("url")
        row["http_status"] = last_document.get("status")

        if (
            not row["blocked_url"] and not row["error"] and same_host(page.url, job["seed"])
            and row["http_status"] is not None and 200 <= row["http_status"] < 300
            and last_document["content_type"] in {"text/html", "application/xhtml+xml", ""}
        ):
            for frame in page.frames:
                if not frame_in_scope(frame, job["seed"]):
                    continue
                try:
                    snapshot = frame.evaluate(INSPECT, bool(args.crawl and job["depth"] < args.depth))
                except PlaywrightError as exc:
                    row["inspection_errors"].append(f"{frame.url}: {str(exc).splitlines()[0]}")
                    continue
                row["document_inspected"] = True
                row["evidence"].extend({**item, "frame_url": frame.url} for item in snapshot["evidence"])
                links.extend(snapshot["links"])
                if frame == page.main_frame:
                    row["title"] = snapshot["title"]
                    auth_label = any(
                        AUTH_HEADING.search(label)
                        for label in [snapshot["title"], *snapshot["authHeadings"]]
                    )
                    likely_auth = auth_path(page.url) or (
                        auth_label and (snapshot["visiblePassword"] or not row["evidence"])
                    )

        row["status"] = classify(row, likely_auth)
        if args.screenshots and row["status"] in {"upload_control", "possible_upload_control"}:
            screenshot = Path("screenshots") / f"{sequence:05d}.png"
            try:
                page.screenshot(path=run_dir / screenshot, full_page=True, timeout=args.timeout_ms)
                row["screenshot"] = screenshot.as_posix()
            except PlaywrightError as exc:
                row["screenshot_error"] = str(exc).splitlines()[0]
    except PlaywrightError as exc:
        row["error"] = str(exc).splitlines()[0]
        row["status"] = classify(row, likely_auth)
    finally:
        context.close()
    if row["status"] in {
        "access_denied", "http_error", "likely_sign_in", "navigation_blocked",
        "scan_error", "sign_in_required",
    }:
        links = []
    return row, list(page_links(links, job["seed"]))


def crawl(browser, seeds, args, run_dir):
    results, limits = [], []
    for seed in seeds:
        pending = deque([{"url": seed, "seed": seed, "depth": 0, "linked_from": None}])
        seen = {seed}
        scanned = 0
        while pending and scanned < args.max_pages:
            job = pending.popleft()
            if results and args.delay_ms:
                time.sleep(args.delay_ms / 1000)
            row, links = inspect_page(browser, job, args, run_dir, len(results) + 1)
            scanned += 1
            results.append(row)
            print(f'{row["status"]:24} {job["url"]}', file=sys.stderr, flush=True)
            if row["final_url"] and same_host(row["final_url"], seed):
                seen.add(normalize_url(row["final_url"]))
            for link in links:
                if link not in seen:
                    seen.add(link)
                    pending.append({
                        "url": link, "seed": seed, "depth": job["depth"] + 1,
                        "linked_from": row["final_url"] or job["url"],
                    })
        if pending:
            limits.append({"seed": seed, "unvisited_queued_urls": len(pending)})
    return results, limits


def html_report(report):
    def show(value):
        return escape(str(value)) if value is not None else "—"

    rows = []
    for row in report["results"]:
        evidence = "".join(
            f'<li><strong>{show(item["kind"].replace("_", " "))}</strong> '
            f'({show(item["confidence"])}) · {show(item["evidence"])}'
            f'<br><small>{show(item["frame_url"])}'
            + (f' · Form action {show(item["formAction"])}' if item.get("formAction") else "")
            + (f' · Accepts {show(item["accept"])}' if item.get("accept") else "")
            + (" · Multiple files" if item.get("multiple") else "")
            + (" · Disabled" if item.get("enabled") is False else "")
            + (" · No visible input or label" if item.get("visible") is False else "")
            + "</small></li>"
            for item in row["evidence"]
        )
        notes = "".join(
            f'<p>{show(note)}</p>'
            for note in (row["error"], row["screenshot_error"], *row["inspection_errors"])
            if note
        )
        blocked = f'<p>Blocked navigation to {show(row["blocked_url"])}</p>' if row["blocked_url"] else ""
        screenshot = (
            f'<a href="{escape(row["screenshot"], quote=True)}">Open screenshot</a>'
            if row["screenshot"] else "—"
        )
        rows.append(
            "<tr>"
            f'<td><strong>{show(row["title"] or row["url"])}</strong><br>'
            f'Requested {show(row["url"])}<br>Final {show(row["final_url"])}<br>'
            f'Seed {show(row["seed"])} · Depth {show(row["depth"])}'
            + (f'<br>Linked from {show(row["linked_from"])}' if row["linked_from"] else "")
            + f'</td><td><strong>{show(row["status"].replace("_", " "))}</strong><br>'
            f'HTTP {show(row["http_status"])}{blocked}{notes}</td>'
            f'<td>{f"<ul>{evidence}</ul>" if evidence else "—"}</td><td>{screenshot}</td></tr>'
        )
    totals = " · ".join(
        f"{show(key.replace('_', ' '))} {value}" for key, value in report["counts"].items()
    )
    limits = "".join(
        f'<li>{show(item["seed"])} reached the page limit with '
        f'{item["unvisited_queued_urls"]} discovered URLs still queued.</li>'
        for item in report["crawl_limits"]
    )
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Upload inventory</title>
<style>
  body {{font: 16px/1.5 system-ui, sans-serif; color: #1c2730; margin: 2rem;}}
  h1 {{margin-bottom: .25rem;}}
  .table {{overflow-x: auto;}}
  table {{width: 100%; min-width: 48rem; border-collapse: collapse;}}
  th, td {{text-align: left; vertical-align: top; padding: .75rem; border-bottom: 1px solid #d4dde3;
           overflow-wrap: anywhere;}}
  th {{background: #eaf0f4;}}
  ul, p {{margin-top: 0;}}
  td ul {{padding-left: 1.25rem;}}
  small {{color: #41545f;}}
</style>
<h1>Upload inventory</h1>
<p>{show(report["started_at"])} · {len(report["results"])} pages checked · {totals}</p>
<p>Evidence comes from logged-out page loads. Server-side upload acceptance is unverified.</p>
{f"<ul>{limits}</ul>" if limits else ""}
<div class="table">
<table>
<thead><tr><th scope="col">Page</th><th scope="col">Result</th><th scope="col">Upload evidence</th><th scope="col">Screenshot</th></tr></thead>
<tbody>{"".join(rows)}</tbody>
</table>
</div>
"""


def integer_at_least(minimum):
    def convert(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("expected an integer") from None
        if number < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}")
        return number
    return convert


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    seeds = parser.add_mutually_exclusive_group(required=True)
    seeds.add_argument("--url", help="one HTTP or HTTPS URL")
    seeds.add_argument("--domains-file", type=Path, help="one hostname or URL per line")
    parser.add_argument("--crawl", action="store_true", help="follow in-scope links")
    parser.add_argument("--depth", type=integer_at_least(0), default=2, help="link hops (default: 2)")
    parser.add_argument("--max-pages", type=integer_at_least(1), default=30,
                        help="page limit per seed, including the seed (default: 30)")
    parser.add_argument("--screenshots", action="store_true", help="save screenshots for upload signals")
    parser.add_argument("--out-dir", type=Path, default=Path("upload-reports"), help="report directory")
    parser.add_argument("--timeout-ms", type=integer_at_least(1), default=15000, help="navigation timeout")
    parser.add_argument("--settle-ms", type=integer_at_least(0), default=750, help="render wait after DOM ready")
    parser.add_argument("--delay-ms", type=integer_at_least(0), default=250, help="delay between pages")
    parser.add_argument("--chromium", type=Path, help="path to an existing Chromium executable")
    args = parser.parse_args(argv)
    urls = []
    if args.url:
        entries = [("--url", args.url)]
    else:
        try:
            lines = args.domains_file.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            parser.error(str(exc))
        entries = [
            (f"{args.domains_file}:{number}", line.strip())
            for number, line in enumerate(lines, 1) if line.strip() and not line.lstrip().startswith("#")
        ]
    for source, value in entries:
        try:
            urls.append(normalize_url(value, allow_bare=bool(args.domains_file)))
        except (ValueError, UnicodeError) as exc:
            parser.error(f"{source}: {exc}")
    if not urls:
        parser.error("the domains file has no entries")
    return args, list(dict.fromkeys(urls))


def main(argv=None):
    args, seeds = parse_args(argv)
    started = datetime.now(timezone.utc)
    try:
        with sync_playwright() as playwright:
            executable = args.chromium
            if executable is None and not Path(playwright.chromium.executable_path).is_file():
                executable = which("chromium") or which("chromium-browser")
            options = {"executable_path": executable} if executable else {}
            browser = playwright.chromium.launch(**options)
            try:
                args.out_dir.mkdir(parents=True, exist_ok=True)
                run_dir = Path(mkdtemp(prefix=started.strftime("scan-%Y%m%dT%H%M%SZ-"), dir=args.out_dir))
                if args.screenshots:
                    (run_dir / "screenshots").mkdir()
                results, limits = crawl(browser, seeds, args, run_dir)
            finally:
                browser.close()
        report = {
            "started_at": started.isoformat(), "seeds": seeds,
            "crawl_depth": args.depth if args.crawl else 0,
            "max_pages_per_seed": args.max_pages,
            "counts": dict(Counter(row["status"] for row in results)),
            "crawl_limits": limits, "results": results,
        }
        (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (run_dir / "report.html").write_text(html_report(report), encoding="utf-8")
    except (OSError, PlaywrightError) as exc:
        print(f"Scan could not complete: {exc}", file=sys.stderr)
        return 1
    print(run_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

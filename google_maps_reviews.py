#!/usr/bin/env python3
"""
Pull Google Maps reviews for a business listing into JSON and CSV.

The script has two fetch paths:
  1. Google's older reviewDialog endpoint, using the Maps data ID.
  2. A Playwright browser session that opens Google Maps and scrolls reviews.

Google frequently blocks datacenter IPs and headless browsers. If the browser
mode shows a limited Maps view, run it locally with --headed, or pass a Chrome
profile using --user-data-dir so Google sees a normal signed-in browser.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class Review:
    review_id: str = ""
    author: str = ""
    rating: float | None = None
    date: str = ""
    text: str = ""
    local_guide: bool = False
    likes_text: str = ""
    owner_response: str = ""
    source: str = ""


def clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def hex_data_id_to_decimal_pair(data_id: str) -> tuple[str, str]:
    parts = data_id.split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected data ID like 0x...:0x..., got {data_id!r}")
    return str(int(parts[0], 16)), str(int(parts[1], 16))


def data_id_arg(value: str) -> str:
    if not re.fullmatch(r"0x[0-9a-fA-F]+:0x[0-9a-fA-F]+", value):
        raise argparse.ArgumentTypeError("expected a Google Maps data ID like 0x1234:0x5678")
    return value


def request_text(url: str, timeout: int = 30) -> tuple[int, str]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "ignore")


def extract_jsonish_arrays(text: str) -> list[Any]:
    """Best-effort parser for Google's XSSI-prefixed array responses."""
    body = text.strip()
    if body.startswith(")]}'"):
        body = body.split("\n", 1)[1] if "\n" in body else body[4:]
    try:
        parsed = json.loads(body)
        return parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        return []


def walk(value: Any):
    if isinstance(value, list):
        yield value
        for item in value:
            yield from walk(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from walk(item)


def reviews_from_google_arrays(parsed: list[Any]) -> list[Review]:
    """
    Heuristic parser for Maps review arrays. Google changes this shape often,
    so this intentionally looks for review-like arrays instead of fixed indexes.
    """
    reviews: list[Review] = []
    seen: set[str] = set()
    for arr in walk(parsed):
        flat_strings = [clean(x) for x in arr if isinstance(x, str) and clean(x)]
        text_blob = " | ".join(flat_strings)
        if not text_blob or not re.search(r"\b(star|stars|Local Guide|ago|review)\b", text_blob, re.I):
            continue

        rating = None
        for item in arr:
            if isinstance(item, (int, float)) and 1 <= float(item) <= 5:
                rating = float(item)
                break
            if isinstance(item, str):
                match = re.search(r"([1-5](?:[.,]\d)?)\s*(?:star|stars)", item, re.I)
                if match:
                    rating = float(match.group(1).replace(",", "."))
                    break

        if rating is None:
            continue

        author = ""
        date = ""
        review_text = ""
        for s in flat_strings:
            if not author and not re.search(r"star|ago|Local Guide|review|photo", s, re.I) and len(s) <= 80:
                author = s
            if not date and re.search(r"(ago|yesterday|today|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", s, re.I):
                date = s
            if len(s) > len(review_text) and not re.search(r"star rating|Google|Maps", s, re.I):
                review_text = s

        key = f"{author}|{rating}|{date}|{review_text}"
        if key in seen:
            continue
        seen.add(key)
        reviews.append(
            Review(
                author=author,
                rating=rating,
                date=date,
                text=review_text,
                local_guide=bool(re.search(r"Local Guide", text_blob, re.I)),
                source="endpoint",
            )
        )
    return reviews


def endpoint_urls(data_id: str, start: int, page_size: int, sort_by: str) -> list[str]:
    y1, y2 = hex_data_id_to_decimal_pair(data_id)
    pb = (
        f"!1m2!1y{y1}!2y{y2}"
        f"!2m2!1i{start}!2i{page_size}"
        f"!3e1!4m5!3b1!4b1!5b1!6b1!7b1!7e81"
    )
    encoded_pb = urllib.parse.quote(pb, safe="!:,")
    escaped_data_id = urllib.parse.quote(data_id, safe=":")
    return [
        (
            "https://www.google.com/async/reviewDialog?"
            f"hl=en_us&async=feature_id:{escaped_data_id},next_page_token:,"
            f"sort_by:{sort_by},start_index:{start},associated_topic:,_fmt:pc"
        ),
        (
            "https://www.google.com/maps/preview/review/listentitiesreviews?"
            f"authuser=0&hl=en&gl=us&pb={encoded_pb}"
        ),
    ]


def fetch_endpoint_reviews(data_id: str, limit: int, sort_by: str) -> list[Review]:
    reviews: list[Review] = []
    seen: set[str] = set()
    page_size = 20
    for start in range(0, max(limit, page_size), page_size):
        page_reviews: list[Review] = []
        for url in endpoint_urls(data_id, start, page_size, sort_by):
            status, text = request_text(url)
            if status >= 400:
                continue
            parsed = extract_jsonish_arrays(text)
            if parsed:
                page_reviews.extend(reviews_from_google_arrays(parsed))
            else:
                page_reviews.extend(reviews_from_html(text))
            if page_reviews:
                break

        if not page_reviews:
            break
        for review in page_reviews:
            key = review.review_id or f"{review.author}|{review.date}|{review.rating}|{review.text}"
            if key in seen:
                continue
            seen.add(key)
            reviews.append(review)
            if len(reviews) >= limit:
                return reviews
    return reviews


def reviews_from_html(text: str) -> list[Review]:
    # Fallback for older reviewDialog HTML fragments.
    reviews: list[Review] = []
    chunks = re.split(r'<div[^>]+(?:data-review-id|class="[^"]*lcorif)', text)
    for chunk in chunks[1:]:
        plain = clean(re.sub(r"<[^>]+>", " ", html.unescape(chunk)))
        rating_match = re.search(r"([1-5](?:[.,]\d)?)\s*(?:star|stars)", plain, re.I)
        rating = float(rating_match.group(1).replace(",", ".")) if rating_match else None
        if rating is None:
            continue
        reviews.append(Review(rating=rating, text=plain[:4000], source="endpoint_html"))
    return reviews


async def fetch_browser_reviews(args: argparse.Namespace) -> list[Review]:
    try:
        from playwright.async_api import async_playwright
    except ModuleNotFoundError:
        raise SystemExit(
            "Playwright is not installed. Install it with:\n"
            "  python -m pip install playwright\n"
            "  python -m playwright install chromium"
        )

    async with async_playwright() as p:
        launch_args = ["--disable-dev-shm-usage", "--no-sandbox"]
        browser_type = p.chromium
        context = None
        browser = None
        if args.user_data_dir:
            context = await browser_type.launch_persistent_context(
                args.user_data_dir,
                headless=not args.headed,
                locale="en-US",
                viewport={"width": 1440, "height": 1100},
                args=launch_args,
            )
        else:
            browser = await browser_type.launch(headless=not args.headed, args=launch_args)
            context = await browser.new_context(
                locale="en-US",
                viewport={"width": 1440, "height": 1100},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )

        page = await context.new_page()
        page.set_default_timeout(15000)
        maps_url = (
            f"https://www.google.com/maps/search/{urllib.parse.quote(args.query)}?hl=en"
            if not args.maps_url
            else args.maps_url
        )
        await page.goto(maps_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3500)
        await dismiss_consent(page)
        await page.wait_for_timeout(2000)

        if not await page.locator("h1").count():
            candidates = page.locator('a.hfpxzc, a[href*="/maps/place"]')
            if await candidates.count():
                await candidates.first.click()
                await page.wait_for_timeout(3500)

        opened = await open_reviews_panel(page)
        if not opened:
            screenshot = str(Path(args.out_json).with_suffix(".maps-debug.png"))
            await page.screenshot(path=screenshot, full_page=True)
            raise SystemExit(
                "Could not open Google Maps reviews panel. "
                f"Saved debug screenshot: {screenshot}. "
                "Try --headed or --user-data-dir with a signed-in browser profile."
            )

        args.google_displayed_review_count = await extract_displayed_review_count(page)
        await sort_reviews(page, args.sort)
        reviews = await collect_reviews_while_scrolling(page, args.limit)
        args.browser_loaded_review_count = len(reviews)

        await context.close()
        if browser:
            await browser.close()
        return dedupe_reviews(reviews)[: args.limit]


async def dismiss_consent(page: Any) -> None:
    for text in ("Accept all", "I agree", "Reject all", "Accept"):
        try:
            button = page.get_by_role("button", name=re.compile(f"^{re.escape(text)}$", re.I)).first
            if await button.count():
                await button.click(timeout=2500)
                await page.wait_for_timeout(1000)
                return
        except Exception:
            pass


async def click_first_visible(locator: Any) -> bool:
    count = await locator.count()
    for i in range(count):
        item = locator.nth(i)
        try:
            if await item.is_visible(timeout=250):
                await item.click(timeout=3000)
                return True
        except Exception:
            pass
    return False


async def open_reviews_panel(page: Any) -> bool:
    locators = [
        page.get_by_role("tab", name=re.compile("reviews", re.I)),
        page.locator('button[jsaction*="pane.rating.moreReviews"]'),
        page.locator('button[aria-label*="review" i]'),
        page.locator('button:has-text("reviews"), button:has-text("Reviews")'),
    ]
    for locator in locators:
        try:
            if await click_first_visible(locator):
                await page.wait_for_timeout(2500)
                return True
        except Exception:
            pass
    return False


async def sort_reviews(page: Any, sort: str) -> None:
    label = {
        "newest": "Newest",
        "relevance": "Most relevant",
        "highest": "Highest rating",
        "lowest": "Lowest rating",
    }.get(sort, "Newest")
    try:
        if await click_first_visible(page.locator('button[aria-label*="Sort" i], button:has-text("Sort")')):
            await page.wait_for_timeout(800)
            await click_first_visible(page.get_by_text(re.compile(label, re.I)))
            await page.wait_for_timeout(1500)
    except Exception:
        pass


async def extract_displayed_review_count(page: Any) -> int | None:
    text = await page.locator("body").inner_text(timeout=5000)
    matches = re.findall(r"\b(\d{1,3}(?:[,.]\d{3})*|\d+)\s+reviews\b", text, flags=re.I)
    if not matches:
        return None
    values = []
    for match in matches:
        digits = re.sub(r"\D", "", match)
        if digits:
            values.append(int(digits))
    return max(values) if values else None


async def collect_reviews_while_scrolling(page: Any, limit: int) -> list[Review]:
    reviews: list[Review] = []
    seen: set[str] = set()
    last_seen = -1
    stable = 0
    for _ in range(360):
        await expand_more(page)
        for review in await extract_reviews_from_page(page):
            key = review.review_id or f"{review.author}|{review.date}|{review.rating}|{review.text}"
            if key in seen:
                continue
            seen.add(key)
            reviews.append(review)
        if len(reviews) >= limit:
            break

        stable = stable + 1 if len(reviews) == last_seen else 0
        last_seen = len(reviews)
        at_bottom = await scroll_reviews(page)
        if stable >= 30 and at_bottom:
            break
        await page.wait_for_timeout(900)

    await expand_more(page)
    for review in await extract_reviews_from_page(page):
        key = review.review_id or f"{review.author}|{review.date}|{review.rating}|{review.text}"
        if key not in seen:
            seen.add(key)
            reviews.append(review)
    return dedupe_reviews(reviews)


async def scroll_reviews(page: Any) -> bool:
    return bool(
        await page.evaluate(
            """
            () => {
              const candidates = [
                ...document.querySelectorAll('div[role="feed"], div.m6QErb, div[role="main"] div')
              ].filter((el) => {
                const box = el.getBoundingClientRect();
                return el.scrollHeight > el.clientHeight + 200 && box.height > 250 && box.width > 250;
              });
              const withReviews = candidates
                .filter((el) => el.querySelector('div[data-review-id], div.jftiEf'));
              const el = (withReviews[0] || candidates[0] || document.scrollingElement);
              if (!el) return true;
              const before = el.scrollTop;
              const distance = Math.max(700, Math.floor(el.clientHeight * 0.9));
              el.scrollBy(0, distance);
              return before + el.clientHeight >= el.scrollHeight - 8;
            }
            """
        )
    )


async def expand_more(page: Any) -> None:
    buttons = page.locator('button:has-text("More"), button[aria-label="See more"]')
    count = min(await buttons.count(), 80)
    for i in range(count):
        try:
            button = buttons.nth(i)
            if await button.is_visible(timeout=100):
                await button.click(timeout=500)
        except Exception:
            pass


async def extract_reviews_from_page(page: Any) -> list[Review]:
    rows = await page.evaluate(
        """
        () => {
          const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
          const cards = [...document.querySelectorAll('div[data-review-id], div.jftiEf')];
          return cards.map((card) => {
            const ratingLabel = card.querySelector('span[role="img"][aria-label*="star"], span[aria-label*="star"]')?.getAttribute('aria-label') || '';
            const ratingMatch = ratingLabel.match(/([0-5](?:[.,]\\d)?)/);
            return {
              review_id: card.getAttribute('data-review-id') || '',
              author: clean(card.querySelector('.d4r55, .WNxzHc')?.textContent || ''),
              rating: ratingMatch ? Number(ratingMatch[1].replace(',', '.')) : null,
              date: clean(card.querySelector('.rsqaWe, .dehysf')?.textContent || ''),
              text: clean(card.querySelector('.MyEned, .wiI7pd')?.textContent || ''),
              local_guide: /Local Guide/i.test(card.textContent || ''),
              likes_text: clean(card.querySelector('.pkWtMe, [aria-label*="like"]')?.textContent || ''),
              owner_response: clean(card.querySelector('.CDe7pd')?.textContent || ''),
              source: 'browser'
            };
          }).filter((r) => r.author || r.text || r.rating);
        }
        """
    )
    return [Review(**row) for row in rows]


def dedupe_reviews(reviews: list[Review]) -> list[Review]:
    out: list[Review] = []
    seen: set[str] = set()
    for review in reviews:
        key = review.review_id or f"{review.author}|{review.date}|{review.rating}|{review.text}"
        if key in seen:
            continue
        seen.add(key)
        out.append(review)
    return out


def write_outputs(reviews: list[Review], args: argparse.Namespace, meta: dict[str, Any]) -> None:
    json_path = Path(args.out_json)
    csv_path = Path(args.out_csv)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    json_path.write_text(
        json.dumps({"meta": meta, "reviews": [asdict(r) for r in reviews]}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(asdict(Review()).keys()))
        writer.writeheader()
        for review in reviews:
            writer.writerow(asdict(review))


def print_summary(reviews: list[Review]) -> None:
    ratings = [r.rating for r in reviews if isinstance(r.rating, (int, float))]
    counts: dict[str, int] = {}
    for rating in ratings:
        key = str(int(rating)) if float(rating).is_integer() else str(rating)
        counts[key] = counts.get(key, 0) + 1
    average = round(sum(ratings) / len(ratings), 3) if ratings else None
    print(json.dumps({"reviews": len(reviews), "average": average, "rating_counts": counts}, indent=2))


def print_count_warning(args: argparse.Namespace, reviews: list[Review]) -> None:
    displayed = getattr(args, "google_displayed_review_count", None)
    if displayed and len(reviews) < displayed:
        print(
            f"Warning: Google displays {displayed} reviews, but only {len(reviews)} "
            "were captured. Google may be filtering, rate-limiting, or hiding some reviews.",
            file=sys.stderr,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export Google Maps reviews to JSON and CSV.")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--query", default="", help="Business name and location to search for.")
    target.add_argument("--maps-url", default="", help="Direct URL to a Google Maps business listing.")
    parser.add_argument(
        "--data-id",
        default=None,
        type=data_id_arg,
        help="Optional Google Maps hex data ID (0x...:0x...) for endpoint mode.",
    )
    parser.add_argument("--limit", type=int, default=220)
    parser.add_argument("--sort", choices=["newest", "relevance", "highest", "lowest"], default="newest")
    parser.add_argument("--mode", choices=["auto", "endpoint", "browser"], default="auto")
    parser.add_argument("--headed", action="store_true", help="Show browser window in Playwright mode.")
    parser.add_argument("--user-data-dir", default="", help="Chrome/Chromium profile dir for signed-in browser mode.")
    parser.add_argument("--out-json", default="exports/google-maps-reviews.json")
    parser.add_argument("--out-csv", default="exports/google-maps-reviews.csv")
    args = parser.parse_args()

    if not (args.query or args.maps_url or args.data_id):
        parser.error("provide --query, --maps-url, or --data-id")
    if args.mode == "browser" and not (args.query or args.maps_url):
        parser.error("browser mode requires --query or --maps-url")
    if args.mode == "endpoint" and not args.data_id:
        parser.error("endpoint mode requires --data-id")
    if args.limit < 1:
        parser.error("--limit must be at least 1")
    return args


def main() -> int:
    args = parse_args()
    started = dt.datetime.now(dt.UTC).isoformat()
    reviews: list[Review] = []

    if args.data_id and args.mode in ("auto", "endpoint"):
        reviews = fetch_endpoint_reviews(
            args.data_id,
            limit=args.limit,
            sort_by={
                "newest": "newestFirst",
                "relevance": "qualityScore",
                "highest": "ratingHigh",
                "lowest": "ratingLow",
            }[args.sort],
        )
        if args.mode == "endpoint" and not reviews:
            print("Endpoint mode returned no reviews.", file=sys.stderr)

    if not reviews and args.mode in ("auto", "browser") and (args.query or args.maps_url):
        import asyncio

        reviews = asyncio.run(fetch_browser_reviews(args))

    if not reviews and args.mode == "auto" and args.data_id and not (args.query or args.maps_url):
        print(
            "Endpoint mode returned no reviews and browser fallback needs --query or --maps-url.",
            file=sys.stderr,
        )

    reviews = dedupe_reviews(reviews)[: args.limit]
    meta = {
        "query": args.query,
        "data_id": args.data_id,
        "maps_url": args.maps_url,
        "mode": args.mode,
        "sort": args.sort,
        "scraped_at": started,
        "count": len(reviews),
        "google_displayed_review_count": getattr(args, "google_displayed_review_count", None),
        "browser_loaded_review_count": getattr(args, "browser_loaded_review_count", None),
    }
    write_outputs(reviews, args, meta)
    print_summary(reviews)
    print_count_warning(args, reviews)
    print(f"Wrote {args.out_json}")
    print(f"Wrote {args.out_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

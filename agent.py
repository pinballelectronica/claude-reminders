#!/usr/bin/env python3
"""
Playwright keyword scraper with Claude Haiku OCR for images.
Config:  sites.md     — per-site URLs, keywords, image flag
State:   .seen.json   — deduplicates alerts across runs
Results: results.md   — append-only match log
"""
import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import anthropic
from dotenv import load_dotenv
from playwright.async_api import async_playwright

load_dotenv()

BASE_DIR = Path(__file__).parent
SITES_FILE = BASE_DIR / "sites.md"
SEEN_FILE = BASE_DIR / ".seen.json"
LOG_FILE = BASE_DIR / "results.md"

SUPPORTED_IMG_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
MAX_IMAGES_PER_PAGE = 100
MIN_IMAGE_BYTES = 2_000  # skip icons/spacers/tracking pixels


# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------

def load_seen() -> set:
    if SEEN_FILE.exists():
        return set(json.loads(SEEN_FILE.read_text()))
    return set()


def save_seen(seen: set):
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2))


def match_id(url: str, keyword: str, context: str) -> str:
    raw = f"{url}|{keyword.lower()}|{context[:120]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


# ---------------------------------------------------------------------------
# Config parsing
# ---------------------------------------------------------------------------

def parse_sites_md(path: Path) -> list[dict]:
    """
    Each ## section is one site:

        ## https://example.com
        keywords: word1, word2, some phrase
        images: true
    """
    text = path.read_text()
    sites = []
    for section in re.split(r"^##\s+", text, flags=re.MULTILINE):
        lines = [l.strip() for l in section.strip().splitlines() if l.strip()]
        if not lines or not lines[0].startswith("http"):
            continue
        url = lines[0].rstrip("/")
        keywords, check_images = [], False
        for line in lines[1:]:
            if m := re.match(r"keywords?:\s*(.+)", line, re.IGNORECASE):
                keywords = [k.strip() for k in m.group(1).split(",") if k.strip()]
            if re.match(r"images?:\s*(yes|true|1)", line, re.IGNORECASE):
                check_images = True
        if keywords:
            sites.append({"url": url, "keywords": keywords, "check_images": check_images})
    return sites


# ---------------------------------------------------------------------------
# Notification + logging
# ---------------------------------------------------------------------------

def notify(title: str, body: str):
    """Desktop notification with terminal fallback."""
    try:
        subprocess.run(["notify-send", "-u", "normal", "-t", "10000", title, body],
                       check=False, timeout=5)
    except Exception:
        pass
    print(f"\n[ALERT] {title}\n{body}")


def log_matches(matches: list[dict]):
    with open(LOG_FILE, "a") as f:
        f.write(f"\n## {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        for m in matches:
            tag = m["source"].upper()
            f.write(f"- **{m['keyword']}** [{tag}] — {m['url']}\n")
            f.write(f"  > {m['context']}\n\n")


# ---------------------------------------------------------------------------
# Image OCR via Claude Haiku
# ---------------------------------------------------------------------------

async def ocr_image(client: anthropic.Anthropic, img_bytes: bytes,
                    media_type: str, keywords: list[str]) -> list[str]:
    kw_list = ", ".join(f'"{k}"' for k in keywords)
    img_b64 = base64.standard_b64encode(img_bytes).decode()
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=128,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": media_type, "data": img_b64},
                },
                {
                    "type": "text",
                    "text": (
                        f"Which of these keywords appear in this image (as readable text or "
                        f"clearly visible content): {kw_list}? "
                        "Reply with ONLY the matching keywords as a comma-separated list, "
                        "or the single word 'none'."
                    ),
                },
            ],
        }],
    )
    result = msg.content[0].text.strip().lower()
    if result == "none" or not result:
        return []
    # strip any quotes Haiku might echo back
    return [k.strip().strip('"').strip("'") for k in result.split(",") if k.strip()]


# ---------------------------------------------------------------------------
# Per-site scrape
# ---------------------------------------------------------------------------

async def _scroll_to_bottom(page, step: int = 800, pause_ms: int = 600):
    """Scroll page in increments so lazy-loaded images are triggered."""
    last_height = await page.evaluate("() => document.body.scrollHeight")
    while True:
        await page.evaluate(f"() => window.scrollBy(0, {step})")
        await page.wait_for_timeout(pause_ms)
        new_height = await page.evaluate("() => document.body.scrollHeight")
        current_y = await page.evaluate("() => window.scrollY + window.innerHeight")
        if current_y >= new_height:
            break
        last_height = new_height
    # scroll back to top so nothing is missed
    await page.evaluate("() => window.scrollTo(0, 0)")

async def scrape_site(page, site: dict, client, seen: set) -> list[dict]:
    url = site["url"]
    keywords = site["keywords"]
    check_images = site["check_images"]
    new_matches = []

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_timeout(1_500)  # let JS render
        # Scroll to bottom in steps to trigger lazy-loaded images
        if check_images:
            await _scroll_to_bottom(page)
    except Exception as e:
        print(f"  [ERROR] Could not load {url}: {e}")
        return []

    # --- Text scan ----------------------------------------------------------
    body_text = await page.evaluate("() => document.body.innerText")
    for kw in keywords:
        for m in re.finditer(re.escape(kw), body_text, re.IGNORECASE):
            s = max(0, m.start() - 80)
            e = min(len(body_text), m.end() + 80)
            ctx = " ".join(body_text[s:e].split())
            mid = match_id(url, kw, ctx)
            if mid not in seen:
                new_matches.append(
                    {"url": url, "keyword": kw, "context": ctx, "id": mid, "source": "text"}
                )
                seen.add(mid)

    # --- Image OCR ----------------------------------------------------------
    if check_images and client:
        imgs = await page.query_selector_all("img")
        checked = 0
        for img_el in imgs:
            if checked >= MAX_IMAGES_PER_PAGE:
                break
            src = (await img_el.get_attribute("src") or
                   await img_el.get_attribute("data-src") or
                   await img_el.get_attribute("data-lazy-src") or "")
            if not src or src.startswith("data:"):
                continue
            abs_src = urljoin(url, src)
            try:
                resp = await page.context.request.get(abs_src, timeout=10_000)
                if not resp.ok:
                    continue
                ctype = resp.headers.get("content-type", "").split(";")[0].strip()
                if ctype not in SUPPORTED_IMG_TYPES:
                    continue
                img_bytes = await resp.body()
                if len(img_bytes) < MIN_IMAGE_BYTES:
                    continue
                checked += 1
                matched_kws = await ocr_image(client, img_bytes, ctype, keywords)
                for kw in matched_kws:
                    mid = match_id(url, kw, f"img:{abs_src}")
                    if mid not in seen:
                        new_matches.append({
                            "url": url, "keyword": kw,
                            "context": f"Image: {abs_src}",
                            "id": mid, "source": "image",
                        })
                        seen.add(mid)
            except Exception as e:
                print(f"  [WARN] Image error ({abs_src}): {e}")

    return new_matches


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def run():
    if not SITES_FILE.exists():
        print(f"[ERROR] sites.md not found at {SITES_FILE}\n"
              f"Copy sites.md.example to sites.md and fill it in.")
        sys.exit(1)

    sites = parse_sites_md(SITES_FILE)
    if not sites:
        print("[ERROR] No valid site entries in sites.md")
        sys.exit(1)

    api_key = os.getenv("ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=api_key) if api_key else None
    if not client:
        print("[WARN] ANTHROPIC_API_KEY not set — image OCR disabled for this run")

    seen = load_seen()
    all_new: list[dict] = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ))
        page = await ctx.new_page()

        for site in sites:
            ts = datetime.now().strftime("%H:%M:%S")
            img_flag = "images=yes" if site["check_images"] else "images=no"
            print(f"[{ts}] {site['url']}  ({len(site['keywords'])} keywords, {img_flag})")
            matches = await scrape_site(page, site, client, seen)
            if matches:
                kws = ", ".join(sorted({m["keyword"] for m in matches}))
                print(f"  → {len(matches)} new match(es): {kws}")
            all_new.extend(matches)

        await browser.close()

    save_seen(seen)

    if all_new:
        log_matches(all_new)
        sites_hit = len({m["url"] for m in all_new})
        summary = f"{len(all_new)} new match(es) across {sites_hit} site(s)"
        kws = ", ".join(sorted({m["keyword"] for m in all_new}))
        notify("Scraper Alert", f"{summary}\nKeywords: {kws}")
    else:
        print("No new matches.")

    return len(all_new)


if __name__ == "__main__":
    asyncio.run(run())

"""Publish our re-encoded product photos so a CSV upload can reference them.

Files go to listing-images/<ASIN>/ in this repository (public) and are committed
and pushed on main. hosted_images.json is written only after every URL answers.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from dropship_desk import config
from dropship_desk.ebay.pictures import MAX_IMAGES, prepare_image
from dropship_desk.upload_items import normalize_asin

REPO_ROOT = Path(__file__).resolve().parents[2]
FOLDER = "listing-images"
BASE_URL = f"https://raw.githubusercontent.com/malicorX/ai_dropshipping/main/{FOLDER}"


def _reachable(url: str) -> bool:
    for attempt in range(5):
        try:
            if httpx.get(url, timeout=20.0).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(2 * (attempt + 1))
    return False


def host_images(value: str, *, repo: Path = REPO_ROOT,
                reachable: Callable[[str], bool] = _reachable) -> list[str]:
    asin = normalize_asin(value)
    if not asin:
        raise ValueError(f"Not an ASIN: {value}")
    product = config.DATA_DIR / "products" / asin
    sources = sorted(p for p in (product / "images").glob("*")
                     if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))[:MAX_IMAGES]
    if not sources:
        raise ValueError(f"{asin} has no saved photos")

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout.strip()

    if git("branch", "--show-current") != "main":
        raise ValueError("Pictures are published from main only")
    target = repo / FOLDER / asin
    target.mkdir(parents=True, exist_ok=True)
    names = []
    for source in sources:
        name, data = prepare_image(source)
        (target / name).write_bytes(data)
        names.append(name)
    relative = f"{FOLDER}/{asin}"
    git("add", "--", relative)
    if git("status", "--porcelain", "--", relative):
        git("commit", "-m", f"Listing pictures for {asin}", "--", relative)
    git("push", "-q", "origin", "main")
    urls = [f"{BASE_URL}/{asin}/{name}" for name in dict.fromkeys(names)]
    missing = [url for url in urls if not reachable(url)]
    if missing:
        raise ValueError(f"Published but not reachable yet: {missing[0]}")
    (product / "hosted_images.json").write_text(json.dumps(urls, indent=2), encoding="utf-8")
    return urls

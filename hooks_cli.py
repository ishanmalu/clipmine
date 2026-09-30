#!/usr/bin/env python3
"""hookmine CLI:  python cli.py "cold plunge" -n 30 --shorts"""
import argparse
import json

import hooks as hookgen
import mine


def main():
    p = argparse.ArgumentParser(description="Mine viral videos for hooks and write new ones.")
    p.add_argument("topic")
    p.add_argument("-n", "--count", type=int, default=30, help="hooks to write")
    p.add_argument("-m", "--mine", type=int, default=25, help="videos to mine")
    p.add_argument("--shorts", action="store_true", help="short-form only (<75s)")
    p.add_argument("--url", action="append", default=[], help="extra TikTok/IG/profile URL (repeatable)")
    p.add_argument("--cookies", help="browser to pull cookies from (chrome/safari/firefox)")
    p.add_argument("--tone", default="")
    p.add_argument("--patterns", action="store_true", help="also print reusable hook templates")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()

    rows = mine.search_youtube(a.topic, limit=a.mine, shorts_only=a.shorts,
                               cookies_from_browser=a.cookies)
    if a.url:
        more, errs = mine.scrape_urls(a.url, cookies_from_browser=a.cookies)
        rows += more
        for e in errs:
            print(f"! {e['url']}: {e['error']}")
    rows.sort(key=lambda r: r["views_per_day"], reverse=True)

    out = hookgen.generate(a.topic, rows, count=a.count, tone=a.tone)
    pats = hookgen.patterns(rows) if a.patterns else []

    if a.json:
        print(json.dumps({"mined": rows, "hooks": out, "patterns": pats}, indent=2))
        return

    print(f"\nMined {len(rows)} videos. Top performers:")
    for r in rows[:8]:
        print(f"  {r['views_per_day']:>9,}/day  {r['title'][:70]}")
    if pats:
        print("\nTemplates:")
        for t in pats:
            print(f"  · {t.get('template')}   ({t.get('angle')})")
    print(f"\n{len(out)} hooks:\n")
    for i, h in enumerate(out, 1):
        print(f"{i:>3}. {h['hook']}")
        print(f"     {h.get('angle','')} — {h.get('why','')}")


if __name__ == "__main__":
    main()

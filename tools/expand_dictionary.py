import urllib.request
from pathlib import Path

WORDS_FILE = Path(__file__).resolve().parent.parent / "assets" / "words_en.txt"

with open(WORDS_FILE, encoding="utf-8") as f:
    existing = {line.strip().lower() for line in f if line.strip()}

print(f"Current word count: {len(existing)}")

urls = [
    "https://raw.githubusercontent.com/dolph/dictionary/master/popular.txt",
    "https://raw.githubusercontent.com/dolph/dictionary/master/enable1.txt",
    "https://raw.githubusercontent.com/dwyl/english-words/master/words.txt",
]

added_count = 0
for url in urls:
    print(f"Fetching {url}...")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            content = resp.read().decode("utf-8", errors="ignore")
            for line in content.splitlines():
                w = line.strip().lower()
                # Must be 3+ chars and alphabetic only
                if len(w) >= 3 and w.isalpha() and w.isascii() and w not in existing:
                    existing.add(w)
                    added_count += 1
    except Exception as e:
        print(f"Failed to fetch {url}: {e}")

sorted_words = sorted(existing)
with open(WORDS_FILE, "w", encoding="utf-8") as f:
    f.write("\n".join(sorted_words) + "\n")

print(f"Added {added_count} new words! New total word count: {len(sorted_words)}")

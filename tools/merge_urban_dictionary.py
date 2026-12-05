import urllib.request
from pathlib import Path

WORDS_FILE = Path(__file__).resolve().parent.parent / "assets" / "words_en.txt"

with open(WORDS_FILE, encoding="utf-8") as f:
    existing = {line.strip().lower() for line in f if line.strip()}

print(f"Current word count: {len(existing)}")

url = "https://raw.githubusercontent.com/hypn/custom-wordlists/master/urbandictionary-words.txt"
print(f"Fetching Urban Dictionary words from {url}...")

req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
added_count = 0
with urllib.request.urlopen(req, timeout=30) as resp:
    for line in resp:
        w = line.decode("utf-8", errors="ignore").strip().lower()
        if 3 <= len(w) <= 25 and w.isalpha() and w.isascii() and w not in existing:
            existing.add(w)
            added_count += 1

sorted_words = sorted(existing)
with open(WORDS_FILE, "w", encoding="utf-8") as f:
    f.write("\n".join(sorted_words) + "\n")

print(f"Added {added_count} new Urban Dictionary words! Total word count: {len(sorted_words)}")

#!/usr/bin/env python3
"""
Word Search Tool for Neixo Dictionary
Search words by starting prefix and display a random sample.
"""

import sys
import random
from pathlib import Path

WORDS_FILE = Path(__file__).resolve().parent.parent / "assets" / "words_en.txt"

def load_words() -> list[str]:
    if not WORDS_FILE.exists():
        print(f"Error: Dictionary file not found at {WORDS_FILE}")
        sys.exit(1)
    with open(WORDS_FILE, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]

def search_prefix(words: list[str], prefix: str):
    prefix = prefix.lower().strip()
    return [w for w in words if w.startswith(prefix)]

def display_results(prefix: str, results: list[str], sample_size: int = 40, alphabetical: bool = False):
    total = len(results)
    if not results:
        print(f"\n❌ No words found starting with '{prefix}'.\n")
        return

    if total <= sample_size or alphabetical:
        sample = results[:sample_size]
        header = f"\n🔍 Found {total:,} words starting with '{prefix}' (showing {len(sample)}):"
    else:
        sample = random.sample(results, sample_size)
        sample.sort()
        header = f"\n🎲 Found {total:,} words starting with '{prefix}' (showing random {len(sample)}):"

    print(header + "\n")
    for i, w in enumerate(sample, 1):
        print(f" {i:>2}. {w:<25} ({len(w)} letters)")
    
    if total > len(sample):
        print(f"\n... and {total - len(sample):,} more words available.")
    print()

def main():
    words = load_words()
    total_words = len(words)

    if len(sys.argv) > 1:
        prefix = sys.argv[1]
        count = 40
        alphabetical = "--alpha" in sys.argv or "-a" in sys.argv
        for arg in sys.argv[2:]:
            if arg.isdigit():
                count = int(arg)

        results = search_prefix(words, prefix)
        display_results(prefix, results, sample_size=count, alphabetical=alphabetical)
        return

    # Interactive mode if no CLI arguments
    print(f"📚 Neixo Dictionary Word Search ({total_words:,} words loaded)")
    print("Type a prefix and press Enter to see random 40 words (or 'q' to quit):\n")
    
    while True:
        try:
            query = input("Enter starting prefix > ").strip()
            if not query:
                continue
            if query.lower() in ("q", "quit", "exit"):
                break
            
            results = search_prefix(words, query)
            display_results(query, results, sample_size=40)

        except (KeyboardInterrupt, EOFError):
            print("\nExiting.")
            break

if __name__ == "__main__":
    main()

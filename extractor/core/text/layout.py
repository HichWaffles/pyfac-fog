"""Whitespace-based reading order for left-to-right document layouts.

Ported from talent-matcher (modules/phase1/layout.py) unchanged apart from this docstring.
"""

from statistics import median


def ordered_regions(words):
    """Return ordered line regions from words with bbox, text and line_id.

    Split wide within-line gaps, then recursively cut columns and horizontal
    sections. Full-width headings prevent a column cut until separated vertically.
    """
    groups = {}
    for word in words:
        groups.setdefault(tuple(word["line_id"]), []).append(word)
    lines = []
    for group in groups.values():
        group.sort(key=lambda w: w["bbox"][0])
        height = median(w["bbox"][3] - w["bbox"][1] for w in group)
        chunks = [[]]
        for word in group:
            if chunks[-1] and word["bbox"][0] - chunks[-1][-1]["bbox"][2] > max(18, height * 1.5):
                chunks.append([])
            chunks[-1].append(word)
        for chunk in chunks:
            lines.append(
                {
                    "bbox": [
                        min(w["bbox"][0] for w in chunk),
                        min(w["bbox"][1] for w in chunk),
                        max(w["bbox"][2] for w in chunk),
                        max(w["bbox"][3] for w in chunk),
                    ],
                    "text": " ".join(w["text"] for w in chunk),
                }
            )

    def gaps(items, axis):
        intervals = sorted((r["bbox"][axis], r["bbox"][axis + 2]) for r in items)
        if not intervals:
            return []
        end = intervals[0][1]
        found = []
        for start, stop in intervals[1:]:
            if start > end:
                found.append((start - end, (start + end) / 2))
            end = max(end, stop)
        return found

    def order(items, depth=0):
        if len(items) < 2 or depth >= 64:
            return sorted(items, key=lambda r: (r["bbox"][1], r["bbox"][0]))
        vertical = [g for g in gaps(items, 0) if g[0] >= 18]
        horizontal = gaps(items, 1)
        if vertical:
            axis, cut = 0, max(vertical)[1]
        elif horizontal:
            axis, cut = 1, max(horizontal)[1]
        else:
            return sorted(items, key=lambda r: (r["bbox"][1], r["bbox"][0]))
        first = [r for r in items if r["bbox"][axis + 2] <= cut]
        second = [r for r in items if r["bbox"][axis] >= cut]
        return order(first, depth + 1) + order(second, depth + 1)

    return order(lines)

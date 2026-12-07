"""Build a chronological short food review from a single raw recording."""
from __future__ import annotations

import re

MAX_REVIEW_UPLOAD = 250 * 1024 * 1024
MAX_REVIEW_SECONDS = 60
FOOD_BEATS = re.compile(
    r"\b(bite|crunch|crispy|texture|flavou?r|taste|tastes|spicy|sweet|salty|sauce|"
    r"rating|rate|worth|verdict|recommend|out of ten|buy again|would get)\b", re.I
)


def review_ranges(words: list[dict], duration: float) -> list[tuple[float, float]]:
    """Trim speech gaps, prioritize opening/verdict, and keep selected beats in order."""
    words = sorted((w for w in words if 0 <= w["start"] < w["end"] <= duration + 0.5),
                   key=lambda w: w["start"])
    if not words:
        return [(0, min(duration, MAX_REVIEW_SECONDS))]
    groups: list[list[dict]] = []
    active: list[dict] = []
    for word in words:
        if active:
            end = active[-1]["end"]
            length = end - active[0]["start"]
            sentence = str(active[-1]["text"]).strip().endswith((".", "?", "!"))
            if word["start"] - end >= 1.65 or length >= 13 or (sentence and length >= 7):
                groups.append(active)
                active = []
        active.append(word)
    groups.append(active)
    # Give the first spoken beat a short lead-in and the last beat room for the reaction.
    ranges = []
    for i, group in enumerate(groups):
        start = max(0, group[0]["start"] - (1.2 if i == 0 else 0.40))
        end = min(duration, group[-1]["end"] + (1.4 if i == len(groups)-1 else 0.58))
        if end > start:
            ranges.append((start, end, " ".join(str(w["text"]).strip() for w in group)))
    if not ranges:
        return [(0, min(duration, MAX_REVIEW_SECONDS))]

    def stitch(indexes):
        out = []
        for i in sorted(indexes):
            a, b, _ = ranges[i]
            if out and a - out[-1][1] < 0.36:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    def seconds(result):
        return sum(b-a for a, b in result)

    indexes = {0, len(ranges)-1}
    result = stitch(indexes)
    if seconds(result) > MAX_REVIEW_SECONDS:
        # Degenerate segment timestamps: honor output cap without fabricating cuts.
        return [(result[0][0], min(result[0][0] + MAX_REVIEW_SECONDS, duration))]
    while True:
        remaining = sorted(
            set(range(len(ranges))) - indexes,
            key=lambda i: (
                bool(FOOD_BEATS.search(ranges[i][2])),
                min(abs(ranges[i][0] - ranges[j][0]) for j in indexes),
                -i,
            ),
            reverse=True,
        )
        for i in remaining:
            candidate = stitch(indexes | {i})
            if len(candidate) <= 10 and seconds(candidate) <= MAX_REVIEW_SECONDS - 0.25:
                indexes.add(i)
                result = candidate
                break
        else:
            return result

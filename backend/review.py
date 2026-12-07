"""Assemble a 30–60 second food review from timestamped speech."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import re

MAX_REVIEW_UPLOAD = 250 * 1024 * 1024
MIN_REVIEW_SECONDS = 30
MAX_REVIEW_SECONDS = 60

BEATS = [
    re.compile(r"\b(bite|crunch|crunchy|crispy|soggy|chewy|texture|tender|juicy)\b", re.I),
    re.compile(r"\b(flavo[u]?r|tastes?|spicy|sweet|salty|sour|bitter|sauce|seasoning|aftertaste)\b", re.I),
    re.compile(r"\b(price|dollars|value|worth|portion|would (?:buy|order|get)|recommend|overpriced)\b", re.I),
    re.compile(r"\b(actually|surprised|expected|better|worse|favorite|honestly|first bite|wow|not bad)\b", re.I),
]
NUM_WORD = r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|twenty|fifty|hundred)"
NUMBER = rf"(?:\d{{1,3}}(?:\.\d+)?|{NUM_WORD}(?:[- ](?:point {NUM_WORD}|and a half))?)"
SCALE = rf"\s*(?:/\s*|out of\s+){NUMBER}\b"
RATING = re.compile(
    rf"\b(?:{NUMBER}{SCALE}|(?:i\s+(?:would\s+|'?d\s+)?(?:give|rate)|i'd\s+(?:give|rate)|"
    rf"i\s*\x27m\s+giving|(?:my|overall|final|the)\s+(?:overall\s+)?(?:rating|score)(?:\s+is)?)"
    rf"\s*(?:(?:it|this|that|a|an|solid|for me|overall)\s+)*{NUMBER}\b(?:{SCALE})?)",
    re.I,
)


def _rating_range(words: list[dict], duration: float) -> tuple[float, float] | None:
    tokens = []
    offsets = []
    position = 0
    for w in words:
        token = str(w["text"]).strip().lower().strip(".,!?;:\"“”")
        token = token.replace("’", "'")
        if not token:
            continue
        offsets.append((position, position + len(token), w))
        tokens.append(token)
        position += len(token) + 1
    line = " ".join(tokens)
    starts = [entry[0] for entry in offsets]
    ends = [entry[1] for entry in offsets]
    candidates = []
    for m in RATING.finditer(line):
        first = bisect_right(ends, m.start())
        last = bisect_left(starts, m.end()) - 1
        if not 0 <= first <= last < len(offsets):
            continue
        section = [entry[2] for entry in offsets[first:last + 1]]
        if any(b["start"] - a["end"] > 1.15 for a, b in zip(section, section[1:])):
            continue
        a, b = section[0]["start"], section[-1]["end"]
        if b - a > 8:
            continue
        # A spoken "overall/final" is stronger evidence than a category score.
        lead = line[max(0, m.start() - 24):m.start()].rstrip(" ,:")
        overall = bool(re.search(r"\b(overall|final)\b", m.group() or "")) or bool(
            re.search(r"\b(overall|final score|final rating)$", lead)
        )
        candidates.append((overall, b, a, last))
    if not candidates:
        return None
    _, b, a, last = max(candidates)
    after = offsets[last+1][2]["start"] if last+1 < len(offsets) else duration
    return max(0, a - 0.22), min(duration, b + 0.58, max(b + 0.12, after - 0.02))


def plan_review(words: list[dict], duration: float) -> tuple[list[tuple[float, float]], bool]:
    """Select useful beats, add source context if needed, and play the actual rating last."""
    if duration < MIN_REVIEW_SECONDS:
        raise ValueError("Upload at least 30 seconds of raw footage for a 30–60 second review.")
    words = sorted((w for w in words if 0 <= w["start"] < w["end"] <= duration + 0.5),
                   key=lambda w: w["start"])
    rating = _rating_range(words, duration)
    speech = [w for w in words if not rating or
              w["end"] <= rating[0] or w["start"] >= rating[1]]

    groups: list[list[dict]] = []
    active: list[dict] = []
    for word in speech:
        if active:
            end = active[-1]["end"]
            length = end - active[0]["start"]
            sentence = str(active[-1]["text"]).strip().endswith((".", "?", "!"))
            crossed_rating = rating and end <= rating[0] and word["start"] >= rating[1]
            if crossed_rating or word["start"] - end >= 1.5 or length >= 11 or (sentence and length >= 6):
                groups.append(active)
                active = []
        active.append(word)
    if active:
        groups.append(active)

    choices = []
    for i, group in enumerate(groups):
        a = max(0, group[0]["start"] - 0.36)
        b = min(duration, group[-1]["end"] + 0.56)
        if rating and group[-1]["end"] <= rating[0]:
            b = min(b, rating[0])
        if rating and group[0]["start"] >= rating[1]:
            a = max(a, rating[1])
        if b > a:
            phrase = " ".join(str(w["text"]).strip() for w in group)
            tags = frozenset(j for j, pattern in enumerate(BEATS) if pattern.search(phrase))
            choices.append((a, b, tags, len(group), i))

    # 59 seconds leaves room for frame/audio rounding during final muxing.
    max_cut = MAX_REVIEW_SECONDS - 1
    selected = []
    covered = set()
    pool = list(choices)

    def regions(items):
        cuts = []
        for a, b, *_ in sorted(items):
            if cuts and a - cuts[-1][1] <= 0.22 and not (
                rating and cuts[-1][1] <= rating[0] and a >= rating[1]
            ):
                cuts[-1] = (cuts[-1][0], max(cuts[-1][1], b))
            else:
                cuts.append((a, b))
        return cuts

    while pool:
        best = max(pool, key=lambda c: (len(c[2] - covered), len(c[2]),
                                       min(c[3], 16), -c[4]))
        pool.remove(best)
        trial = regions([*selected, best])
        end_length = rating[1] - rating[0] if rating else 0
        combined = sum(b-a for a, b in trial) + end_length
        previous = sum(b-a for a, b in regions(selected)) + end_length
        if not best[2] and previous >= 33:
            continue
        if combined <= max_cut and len(trial) <= (8 if rating else 9):
            selected.append(best)
            covered.update(best[2])
    cuts = regions(selected)
    if not cuts and not rating:
        return [(0, min(duration, max_cut))], False

    # Preserve the rating as its own final audio beat. If speech cuts alone are
    # too short, extend into unused original footage instead of adding filler.
    tagged = sorted([(a, b, False) for a, b in cuts] +
                    ([(rating[0], rating[1], True)] if rating else []))
    need = min(duration, MIN_REVIEW_SECONDS + 0.4) - sum(b-a for a, b, _ in tagged)
    for i in sorted(range(len(tagged)), key=lambda i: (tagged[i][2], i)):
        if need <= 0:
            break
        a, b, is_rating = tagged[i]
        limit_left = tagged[i - 1][1] if i else 0
        limit_right = tagged[i + 1][0] if i + 1 < len(tagged) else duration
        left = min(need, max(0, a - limit_left))
        a -= left
        need -= left
        # Never append content after the rating. Earlier footage may go
        # immediately before the rating even when the rating occurred first.
        right = 0 if is_rating else min(need, max(0, limit_right - b))
        tagged[i] = (a, b + right, is_rating)
        need -= right
    if need > .005 and rating:
        a, b, _ = tagged[-1]
        if tagged[-1][2] and duration > b + .12:
            # A rating at the start can still end the edit: move the following
            # raw footage just before the spoken rating.
            tagged.append((b, min(duration, b + need), False))
    output = [(a, b) for a, b, end in tagged if not end and b - a > .05]
    output.extend((a, b) for a, b, end in tagged if end)
    return output, bool(rating)

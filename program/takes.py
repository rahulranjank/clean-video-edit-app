"""Which takes make the first cut.

Every spoken piece (speech between two pauses) is heard on its own. This file cleans up what was heard,
finds pieces that were said again later, and keeps the last complete take of each line."""
import difflib, re, unicodedata

LOOK_AHEAD = 150         # look for a repeat of a line this many seconds ahead
SAID_AGAIN = 0.70        # how much of a line must come back later before the earlier one is dropped
SAME_OPENING = 0.48      # how alike two whole lines must be if they begin the same way (different lines: 0.31 at most)
NO_OPENING = 0.57        # the same if they begin differently (different lines: 0.51 at most)
MARKERS = ("finalcut", "फाइनलकट", "फायनलकट", "फाइनलकत", "फाइनलकाट")
JUNK = {"झाल"}           # the model writes this when nobody speaks
JOINERS = {"और", "तो", "कि", "की", "फिर", "लेकिन", "पर", "यानी", "यानि", "and", "so", "but", "then"}


def norm(text):
    text = unicodedata.normalize("NFD", text.lower()).replace("\u093c", "")
    return "".join(c for c in text if unicodedata.category(c)[0] in "LMN")


NUMBERS = """एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस
इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस
अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास""".split()
THOUSAND = re.compile("(ह|व)ज(ा)?र(े)?")          # hazaar, also as it is often misheard


def bones(word):
    """A word without vowel signs and doubled letters: the spelling of numbers changes from one try to the next."""
    word = "".join(c for c in word.replace("ई", "इ") if unicodedata.category(c)[0] in "LN" and c != "अ")
    return re.sub(r"(.)\1+", r"\1", word)


def years(toks):
    """A year is heard as "2027" in one try and as words in the next. Write both as digits, to compare them."""
    out, i = [], 0
    while i < len(toks):
        t, used = toks[i], 0
        if t == "दो" and i + 1 < len(toks) and THOUSAND.fullmatch(toks[i + 1]):
            used = 2
        elif t.startswith("दो") and (THOUSAND.fullmatch(t[2:]) or t == "दोजरे"):
            used = 1
        rest = toks[i + used] if used and i + used < len(toks) else ""
        number = int(rest) if re.fullmatch("[0-9]{1,2}", rest) else 0
        if rest and not number:
            like = [difflib.SequenceMatcher(None, bones(rest), bones(norm(n)), autojunk=False).ratio() for n in NUMBERS]
            number = like.index(max(like)) + 1 if max(like) >= 0.8 else 0
        if number:
            out.append(str(2000 + number))
            i += used + 1
        else:
            out.append(t)
            i += 1
    return out


def noise(word):
    """One letter over and over, like "ooooo": the model writes this for a sound that is not speech."""
    return len(word) >= 4 and len(set(word)) == 1


def same(a, b):
    """Two words that are the same, allowing for spelling and mishearing."""
    if a == b:
        return True
    if min(len(a), len(b)) < 3:
        return False
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= (0.75 if min(len(a), len(b)) < 5 else 0.6)


def found(a, b):
    """How much of a (0 to 1) comes back in b, in the same order. Long words count more."""
    if not a:
        return 0.0
    row = [0] * (len(b) + 1)
    for x in a:
        last = 0
        for j, y in enumerate(b, 1):
            keep = row[j]
            row[j] = max(row[j], row[j - 1], last + len(x) if same(x, y) else 0)
            last = keep
    return row[-1] / sum(map(len, a))


def likeness(a, b):
    return max(found(a, b), difflib.SequenceMatcher(None, "".join(a), "".join(b), autojunk=False).ratio())


def starts_like(a, b):
    """a begins the way b begins."""
    n = min(3, len(a))
    return found(a[:n], b[:n + 2]) >= 0.6


def clean_words(words, sure, end):
    """Take out what the model makes up in silence: words with no length, loops and doubled lines."""
    words = [w for w in words if norm(w["w"]) and not noise(norm(w["w"]))]
    heard = len(words)
    while words and (norm(words[-1]["w"]) in JUNK or words[-1]["s"] >= end - 0.02 or words[-1]["e"] - words[-1]["s"] < 0.03):
        words.pop()
    toks, looped = [norm(w["w"]) for w in words], False
    if len(words) < heard:                          # the rest of a doubled line whose end had no length
        for size in range(min(4, len(toks) // 2), 0, -1):
            if toks[-size:] == toks[:size]:
                del words[-size:], toks[-size:]
                break
    for size in range(1, len(toks) // 2 + 1):       # the same words again, with no time to say them
        i = 0
        while i + 2 * size <= len(toks):
            first, again = words[i:i + size], words[i + size:i + 2 * size]
            if toks[i:i + size] == toks[i + size:i + 2 * size]:
                quick = size > 1 and (again[-1]["e"] - again[0]["s"]) < 0.5 * (first[-1]["e"] - first[0]["s"])
                loop = size <= 2 and i + 3 * size <= len(toks) and toks[i:i + size] == toks[i + 2 * size:i + 3 * size]
                if quick or loop:
                    while loop and toks[i:i + size] == toks[i + 2 * size:i + 3 * size]:
                        del words[i + 2 * size:i + 3 * size], toks[i + 2 * size:i + 3 * size]
                        looped = True
                    del words[i + size:i + 2 * size], toks[i + size:i + 2 * size]
                    continue
            i += 1
    for size in range(1, len(toks)):                # a doubled line that was cut off half way
        if size >= 3 and toks[-size:] == toks[:size] and len(toks) > size and size < len(toks) - size + 1:
            if words[-1]["e"] - words[-size]["s"] < 0.5 * (words[size - 1]["e"] - words[0]["s"]):
                del words[-size:]
                break
    return [] if len(words) <= 2 and (sure < -0.7 or looped) else words


def pieces_to_units(pieces):
    """pieces: [{"s", "e", "sure", "w": [{"s", "e", "w"}]}] -> units, split where a line was started again."""
    units = []
    for p in pieces:
        words = clean_words(list(p["w"]), p["sure"], p["e"])
        if not words:
            continue
        toks, cuts = [norm(w["w"]) for w in words], [0]
        i = 1
        while i + 1 < len(toks):                    # "in Russia people their | in Russia people on new year ..."
            head = toks[cuts[-1]:i]
            long_word = max(words[i]["e"] - words[i]["s"], words[i - 1]["e"] - words[i - 1]["s"]) >= 0.55
            if 2 <= len(head) <= 5 and toks[i] == head[0] and len(toks) - i > len(head) and long_word \
                    and found(head[:3], toks[i:i + 3]) >= 0.9:
                cuts.append(i)
            i += 1
        marks = [i for i in range(len(toks) - 1) if toks[i] + toks[i + 1] in MARKERS]
        for i in marks:
            cuts += [i, i + 2]
        cuts = sorted({c for c in cuts if c < len(toks)})
        for a, b in zip(cuts, cuts[1:] + [len(toks)]):
            s = p["s"] if a == 0 else words[a]["s"]
            e = p["e"] if b == len(toks) else words[b - 1]["e"]
            units.append({"s": s, "e": e, "tok": toks[a:b], "words": words[a:b], "text": " ".join(w["w"] for w in words[a:b]),
                          "keep": True, "why": "", "sure": p["sure"], "group": None, "marker": a in marks})
    for n, u in enumerate(units):
        u["group"] = n
    return units


def join_group(units, a, b):
    old, new = units[a]["group"], units[b]["group"]
    for u in units:
        if u["group"] == old:
            u["group"] = new


def pick(units):
    """Mark the units that are not needed. Works like a person: the last complete take of each line stays."""
    for u in units:
        if u["marker"]:
            u.update(keep=False, why="final cut")
    talk = [n for n, u in enumerate(units) if not u["marker"]]
    for x, i in enumerate(talk):
        a = units[i]
        for y in range(x + 1, len(talk)):
            j = talk[y]
            b = units[j]
            if b["s"] - a["e"] > LOOK_AHEAD:
                break
            said, again_said = years(a["tok"]), years(b["tok"])
            after = list(b["tok"])                  # the next try may be spread over a few pieces
            for k in talk[y + 1:y + 3]:
                if len(after) < 1.3 * len(a["tok"]) + 2:
                    after += units[k]["tok"]
            after = years(after)
            opening = starts_like(said, again_said)
            if len(a["tok"]) <= 2:
                again = found(a["tok"], b["tok"][:len(a["tok"]) + 1]) >= 0.6 and y - x <= 3
            else:
                size = len("".join(again_said)) / len("".join(said))
                again = (opening and found(said, after) >= SAID_AGAIN) or found(said, again_said) >= 0.8 or \
                    (size >= 0.58 and likeness(said, again_said) >= (SAME_OPENING if opening else NO_OPENING))
            if again:
                a.update(keep=False, why="said again later")
                join_group(units, i, j)
                if opening or likeness(said, again_said) >= 0.7:     # broken bits between two tries of the same line
                    rest = [t for k in talk[y:y + 5] for t in units[k]["tok"]]
                    for k in talk[x + 1:y]:
                        c = units[k]
                        if c["keep"] and (len(c["tok"]) <= 3 or found(c["tok"], rest) >= 0.5):
                            c.update(keep=False, why="broken try")
                break
    kept = [n for n in talk if units[n]["keep"]]
    for x, j in enumerate(kept):                    # a try that broke off after the good take
        b = units[j]
        for i in kept[max(0, x - 3):x]:
            a = units[i]
            if a["keep"] and b["s"] - a["e"] < 40 and len(b["tok"]) < 0.8 * len(a["tok"]) and len(b["tok"]) >= 2 \
                    and starts_like(b["tok"], a["tok"]) and found(b["tok"], a["tok"][:len(b["tok"]) + 2]) >= 0.8:
                b.update(keep=False, why="incomplete take")
                join_group(units, j, i)
    for n in talk:
        u = units[n]
        if u["keep"] and len(u["tok"]) <= 2 and u["sure"] < -0.45:
            u.update(keep=False, why="not clear")
    kept = [n for n in talk if units[n]["keep"]]
    for i, j in zip(kept, kept[1:]):                # the end of a line that was said again as the next line
        a, b = units[i], units[j]
        if j == i + 1:
            continue
        for size in range(min(6, len(a["tok"]) - 3), 2, -1):
            tail = a["tok"][-size:]
            if tail[0] in JOINERS and same(tail[0], b["tok"][0]) and found(tail[:4], b["tok"][:5]) >= 0.55:
                cut = a["words"][-size]["s"]
                a.update(tok=a["tok"][:-size], words=a["words"][:-size], text=" ".join(w["w"] for w in a["words"][:-size]),
                         e=max(a["words"][-size - 1]["e"], cut - 0.05))
                break
    return units

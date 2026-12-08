"""Build deterministic DocType lookups from live schema and selected pack vocabulary."""
import re
from collections import defaultdict
from difflib import SequenceMatcher

from app.knowledge_packs.loader import KnowledgePack, VocabularyEntry

IRREGULAR = {"person": "people", "entry": "entries"}


def normalize(phrase: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", phrase.casefold()))


def resembles_word(actual: str, expected: str) -> bool:
    return (min(len(actual), len(expected)) >= 4
            and abs(len(actual) - len(expected)) <= 1
            and SequenceMatcher(None, actual, expected, autojunk=False).ratio() >= 0.75)


def transposed_aliases(text: str, aliases, *, prefix_only: bool = False) -> list[str]:
    """Match catalog words with one pair of adjacent letters swapped."""
    words = text.split()
    matches = {}
    for word in words[:1] if prefix_only else words:
        if len(word) < 5 or not word.isalpha() or word in aliases:
            continue
        for index in range(len(word) - 1):
            candidate = word[:index] + word[index + 1] + word[index] + word[index + 2:]
            if candidate in aliases:
                matches[candidate] = None
    return list(matches)


def fuzzy_aliases(text: str, aliases, *, prefix_only: bool = False) -> list[str]:
    """Find multiword catalog aliases with one misspelled token and an exact anchor."""
    words = text.split()
    vocabulary = set(words)
    hits = []
    for alias in aliases:
        parts = alias.split()
        if len(parts) < 2 or len(parts) > len(words) or not vocabulary.intersection(parts):
            continue
        starts = (0,) if prefix_only else range(len(words) - len(parts) + 1)
        for start in starts:
            pairs = list(zip(words[start:start + len(parts)], parts))
            differences = [(actual, expected) for actual, expected in pairs if actual != expected]
            if len(differences) == 1 and resembles_word(*differences[0]):
                hits.append(alias)
                break
    return hits


def named_targets(text: str, aliases: dict[str, list[str]]) -> list[str]:
    padded = f" {text} "
    keys = [key for key in aliases if key == text or len(key) >= 3 and f" {key} " in padded]
    if not keys:
        return []
    pattern = "|".join(map(re.escape, sorted(keys, key=lambda key: (-len(key), key))))
    return list(dict.fromkeys(target for match in re.finditer(rf"\b(?:{pattern})\b", text)
                              for target in aliases[match[0]]))


def _plural(phrase: str) -> str:
    words = phrase.split()
    if not words:
        return ""
    last = words[-1]
    if last in IRREGULAR:
        words[-1] = IRREGULAR[last]
    elif last.endswith(("ss", "sh", "ch", "x", "z")):
        words[-1] += "es"
    elif last.endswith("y") and len(last) > 1 and last[-2] not in "aeiou":
        words[-1] = last[:-1] + "ies"
    elif not last.endswith("s"):
        words[-1] += "s"
    return " ".join(words)


def build_maps(schemas: dict[str, dict], packs: tuple[KnowledgePack, ...]) -> tuple[dict, dict]:
    aliases = defaultdict(set)
    keywords = defaultdict(set)

    def add(mapping, phrase: str, target: str):
        key = normalize(phrase)
        if key and target in schemas:
            mapping[key].add(target)

    for name, schema in schemas.items():
        for label in (name, schema["label"]):
            key = normalize(label)
            add(aliases, key, name)
            add(aliases, _plural(key), name)
            add(keywords, key, name)
        add(keywords, schema["module"], name)
        indexed_fields = {field["fieldname"]: field["label"] for field in schema["fields"]}
        for field in schema["search_fields"]:
            add(keywords, field, name)
            add(keywords, indexed_fields.get(field, ""), name)

    canonical = sorted(schemas, key=lambda name: (-len(normalize(name)), name))
    for pack in packs:
        for alias, target in pack.aliases.items():
            for name in target if isinstance(target, tuple) else (target,):
                add(aliases, alias, name)
                add(keywords, alias, name)
        for phrase, value in {**pack.kpis, **pack.vocabulary}.items():
            if isinstance(value, VocabularyEntry):
                target = value.target_doctype
            else:
                source = f" {normalize(value)} "
                target = next((name for name in canonical if f" {normalize(name)} " in source), None)
            if target:
                add(keywords, phrase, target)
    return ({key: sorted(values) for key, values in sorted(aliases.items())},
            {key: sorted(values) for key, values in sorted(keywords.items())})

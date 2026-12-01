"""Read-only projections of a conversation for the live AI tasks."""
import re
import unicodedata

from .dialogue_policy import is_correction, stop_signal


_PAST_REFERENCE = re.compile(r"その前|前に|以前|最初に|先ほど|さっき|言い直|訂正")


def _subject_fragments(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    return {part for i in range(len(value) - 3) if (part := value[i:i + 4]).isalnum()
            and any(ch.isascii() or "ァ" <= ch <= "ヶ" or "一" <= ch <= "龯" for ch in part)}


def _relevant_visitor_turns(messages, current):
    if not _PAST_REFERENCE.search(current):
        return []
    clues = _subject_fragments(current)
    matches = []
    for index, row in enumerate(messages):
        if row["role"] == "user":
            score = len(clues & _subject_fragments(row["text"]))
            if score:
                matches.append((score, index))
    selected = sorted(index for _, index in sorted(matches, reverse=True)[:2])
    return [messages[index] for index in selected]


def dialogue_messages(messages):
    if not messages:
        return []
    earlier = messages[:-7]
    related = _relevant_visitor_turns(earlier, messages[-1]["text"])
    if not related:
        # Preserve the latest explicit correction after the immediate window.
        correction = next((row for row in reversed(earlier) if row["role"] == "user" and is_correction(row["text"])), None)
        related = [correction] if correction else []
    rows = related + messages[-7:]
    return [{key: row[key] for key in ("id", "role", "text", "interaction") if key in row} for row in rows]


def conversation_context(messages):
    """Recent turns plus exact older visitor messages that affect how to reply."""
    earlier, recent = messages[:-7], messages[-7:]
    selected = _relevant_visitor_turns(earlier, messages[-1]["text"]) if messages else []
    for test in (is_correction, lambda text: stop_signal(text, expanded=True) == "accept_boundary"):
        turn = next((row for row in reversed(earlier) if row["role"] == "user" and test(row["text"])), None)
        if turn:
            selected.append(turn)
    # Skip long messages whole when adding older context, so a later part of a
    # quote cannot silently disappear. The current message remains available.
    return {
        "messages": dialogue_messages(recent),
        "prior_visitor_excerpts": [
            {key: row[key] for key in ("id", "text") if key in row}
            for row in earlier if any(item is row for item in selected) and len(row["text"]) <= 450
        ],
    }


def routing_history(messages):
    # A guide reply can establish the conversational referent. It is not a
    # source of facility facts, and no document excerpts or metadata are sent.
    earlier = _relevant_visitor_turns(messages[:-5], messages[-1]["text"])
    return [{"role": row["role"], "text": row["text"][:800]} for row in earlier + messages[-5:-1]]

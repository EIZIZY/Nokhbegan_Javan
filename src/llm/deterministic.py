from __future__ import annotations

import re

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.؟!؛])\s+")
_TRAILING_PUNCT_RE = re.compile(r"[\s،,;؛:.\-]+$")


class DeterministicLLM:
    """Offline, zero-network Persian text condenser based on sentence boundaries."""

    def summarize_for_post(self, text: str, max_chars: int = 320) -> str:
        """Accumulate lead sentences up to ``max_chars`` without cutting mid-word."""
        cleaned = text.strip()
        if not cleaned or max_chars <= 0:
            return ""
        if len(cleaned) <= max_chars:
            return cleaned

        sentences = self._split_sentences(cleaned)
        if not sentences:
            return self._trim_word_safe(cleaned, max_chars)

        selected: list[str] = []
        current_len = 0
        for sentence in sentences:
            sep_len = 1 if selected else 0
            if current_len + sep_len + len(sentence) <= max_chars:
                selected.append(sentence)
                current_len += sep_len + len(sentence)
            else:
                break

        if selected:
            return " ".join(selected)

        return self._trim_word_safe(sentences[0], max_chars)

    @staticmethod
    def _split_sentences(text: str) -> list[str]:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        sentences: list[str] = []
        for raw_line in normalized.split("\n"):
            line = re.sub(r"[ \t]+", " ", raw_line).strip()
            if not line:
                continue
            for part in _SENTENCE_SPLIT_RE.split(line):
                piece = part.strip()
                if piece:
                    sentences.append(piece)
        return sentences

    @staticmethod
    def _trim_word_safe(text: str, max_chars: int) -> str:
        if max_chars == 1:
            return "…"
        if len(text) <= max_chars:
            return text

        limit = max_chars - 1
        candidate = text[:limit]
        next_char = text[limit] if limit < len(text) else " "

        if not next_char.isspace():
            last_space = candidate.rfind(" ")
            if last_space > 0:
                candidate = candidate[:last_space]

        trimmed = _TRAILING_PUNCT_RE.sub("", candidate).strip()
        if not trimmed:
            trimmed = text[:limit].rstrip()
        return f"{trimmed}…"

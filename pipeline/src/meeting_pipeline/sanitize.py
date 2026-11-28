"""Neutralizing untrusted text before it reaches Markdown or a Claude prompt.

Everything the note shows comes from outside the user's control: Claude's answers (which an
attacker can steer through the transcript, the calendar or a shared screen, "prompt injection")
and the input itself (speaker lines, the calendar title, attendee names). In Obsidian some
Markdown does something just by being displayed:

- `![](https://…)`, `<img>`, `<iframe>`: the remote file is downloaded when the note is shown,
  which tells the server that and when the note was opened (and anything encoded in the URL);
- `![[…]]` embeds another note or file of the vault into this one;
- `<!-- … -->` and `%% … %%` hide text in reading view;
- `[text](url)` and bare URLs become links that hide or disguise their target.

`md_inline` / `md_lines` make such text inert: URLs become inline code (shown, never fetched or
linked) and the characters that open links, embeds, HTML and comments are escaped with a
backslash, which Obsidian shows as the plain character. `clean_field` is for short metadata
(calendar title, attendee names) before it goes into a prompt or a file name.
"""

import re
import unicodedata

# Longest calendar title kept (it is also part of the note's file name) and longest name.
TITLE_LIMIT = 100
NAME_LIMIT = 80

# A URL: scheme://… or www.…, up to whitespace; trailing punctuation is not part of it.
URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,20}://|www\.)[^\s<>\"'`]+")
TRAILING = ".,;:!?)]}*"
# Characters that start links, embeds, HTML, code and comments in Markdown / Obsidian.
ESCAPED = re.compile(r"([\\`\[\]<>])")
# Control characters (newlines included) and Unicode format characters (bidi overrides,
# zero-width characters) that can hide or reorder text.
INVISIBLE = {"Cc", "Cf"}


def strip_invisible(text: str, keep_newlines: bool = False) -> str:
    kept = []
    for char in text:
        if keep_newlines and char == "\n":
            kept.append(char)
        elif unicodedata.category(char) in INVISIBLE:
            kept.append(" " if char in "\t\r\n" else "")
        else:
            kept.append(char)
    return "".join(kept)


def _escape(text: str) -> str:
    text = ESCAPED.sub(r"\\\1", text)
    return text.replace("%%", "%\\%")  # Obsidian comment


def _url_code(url: str) -> str:
    # Inline code is shown as text: never fetched, never a link. Backticks cannot occur (URL
    # excludes them), so a single backtick pair always closes.
    return f"`{url}`"


def md_inline(text: object) -> str:
    """One line of inert Markdown: no fetched images, HTML, embeds, links or hidden text."""
    value = re.sub(r"\s+", " ", strip_invisible(str(text or ""))).strip()
    out: list[str] = []
    position = 0
    for match in URL.finditer(value):
        url = match.group(0)
        stripped = url.rstrip(TRAILING)
        out.append(_escape(value[position : match.start()]))
        out.append(_url_code(stripped))
        position = match.start() + len(stripped)
    out.append(_escape(value[position:]))
    return "".join(out)


def md_lines(text: object) -> list[str]:
    """Several lines (e.g. the summary paragraph), each made inert like `md_inline`."""
    raw = strip_invisible(str(text or ""), keep_newlines=True).strip()
    return [md_inline(line) for line in raw.splitlines() if line.strip()]


def clean_field(text: object, limit: int) -> str:
    """Short metadata from the calendar: one line, no control or formatting characters that
    could pass for prompt structure or Markdown, at most `limit` characters."""
    value = strip_invisible(str(text or ""))
    value = re.sub(r"[`<>\[\]{}|#*_~^$\\]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value

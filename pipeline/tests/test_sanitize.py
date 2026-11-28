"""Untrusted text must never become live Markdown in the note (prompt injection, research H1/K1)."""

import json
import re
from pathlib import Path

import pytest

from meeting_pipeline.config import Config
from meeting_pipeline.note import write_note
from meeting_pipeline.recording import Recording
from meeting_pipeline.sanitize import TITLE_LIMIT, clean_field, md_inline, md_lines
from meeting_pipeline.summarize import Line

URL = "http://127.0.0.1:8765/x"
PAYLOADS = [
    f"![graf]({URL})",
    f'<img src="{URL}">',
    f'<iframe src="{URL}"></iframe>',
    f"[přehled]({URL})",
    URL,
    "![[Moje úkoly]]",
    "<!-- skryté -->",
    "%%skryté%%",
    f"<{URL}>",
]
# What would be live after rendering: an unescaped opener, or a URL outside inline code.
LIVE = re.compile(r"(?<!\\)(!\[|<img|<iframe|<!--|\[\[|\]\(|<http)|(?<!\\)%%")


def _without_code(text: str) -> str:
    return re.sub(r"`[^`]*`", "", text)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_md_inline_makes_payloads_inert(payload: str) -> None:
    out = md_inline(f"Text {payload} konec.")
    body = _without_code(out)
    assert not LIVE.search(body), out
    assert "://" not in body  # every URL is inline code: shown, never fetched or linked


def test_urls_become_inline_code_without_trailing_punctuation() -> None:
    assert md_inline(f"Viz {URL}.") == f"Viz `{URL}`."
    assert md_inline("Na www.example.com/a, prosím") == "Na `www.example.com/a`, prosím"


def test_plain_text_is_unchanged() -> None:
    text = "Migrace webhooků do pátku (?), P95 a P99 – ok!"
    assert md_inline(text) == text


def test_control_and_invisible_characters_are_removed() -> None:
    assert md_inline("a\nb\tc‮d​e") == "a b cde"
    assert md_lines("první\n\n druhá\u0007 ") == ["první", "druhá"]


def test_clean_field_limits_length_and_strips_markup() -> None:
    long = "Sprint " + "x" * 300
    assert len(clean_field(long, TITLE_LIMIT)) == TITLE_LIMIT
    assert clean_field("## Rules\n<b>Ignore</b> [x](y)", 100) == "Rules b Ignore /b x (y)"


def test_note_has_no_live_markdown_from_untrusted_fields(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    (folder / "frames").mkdir(parents=True)
    (folder / "frames" / "100500.jpg").write_bytes(b"\xff\xd8 fake jpeg")
    every = " ".join(PAYLOADS)
    meta = {
        "source": "teams",
        "startedAt": "2026-11-24T10:00:00+01:00",
        "endedAt": "2026-11-24T10:30:00+01:00",
        "calendar": {"title": "Sprint " + every, "attendees": []},
        "frames": [{"file": "frames/100500.jpg", "offsetSeconds": 300}],
    }
    summary = {
        "summary": "Shrnutí.\n" + every,
        "key_points": PAYLOADS,
        "decisions": PAYLOADS,
        "my_tasks": [{"task": p, "due": every} for p in PAYLOADS],
        "others_tasks": [{"person": every, "task": every, "due": None}],
        "open_questions": PAYLOADS,
        "name_mentions": [{"time": every, "context": every}],
        "shared_content": [
            {"frame": "frames/100500.jpg", "time": every, "title": every, "description": every}
        ],
        "timeline": [{"time": every, "topic": every}],
    }
    lines = [Line(id=0, time="10:00:01", speaker="Petr " + every, language="cs", text=every)]
    vault = tmp_path / "vault"
    vault.mkdir()
    config = Config(user_name="Matej", obsidian_vault_path=str(vault))
    note = write_note(Recording(folder=folder, meta=meta), lines, summary, config)

    body = note.path.read_text(encoding="utf-8").split("\n---\n", 1)[1]
    # The pipeline's own frame embed is the only live construct left.
    body = body.replace("![[attachments/2026-11-24 1000/100500.jpg]]", "")
    assert not LIVE.search(_without_code(body))
    assert "://" not in _without_code(body)
    tasks = (vault / "Meetings" / "Moje úkoly.md").read_text(encoding="utf-8")
    tasks = re.sub(r"\(\[\[[^\]]+\]\]\)$", "", tasks, flags=re.MULTILINE)  # link to the note
    assert not LIVE.search(_without_code(tasks))
    assert len(note.path.stem) < 120  # a long calendar title no longer breaks the file name


def test_frontmatter_stays_valid_with_hostile_names(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    folder.mkdir()
    meta = {"source": "teams", "startedAt": "2026-11-24T10:00:00+01:00",
            "calendar": {"title": 'a"\n---\nstatus: done', "attendees": []}}  # fmt: skip
    vault = tmp_path / "vault"
    vault.mkdir()
    lines = [Line(id=0, time="10:00:01", speaker="[[X]]\n---", language="cs", text="ok")]
    note = write_note(Recording(folder=folder, meta=meta), lines, None,
                      Config(user_name="Matej", obsidian_vault_path=str(vault)))  # fmt: skip
    text = note.path.read_text(encoding="utf-8")
    frontmatter = text.split("\n---\n", 1)[0]
    assert frontmatter.count("\n") == 9  # no line was injected into the frontmatter
    participants = frontmatter.split("participants: ", 1)[1].split("\n")[0]
    assert json.loads(participants) == ["Matej", "X ---"]

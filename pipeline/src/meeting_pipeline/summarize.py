"""Claude steps: clean the transcript (names, misrecognized terms) and write the note content.

Both results are cached in the recording folder (cleaned.json, summary.json), so a re-run after a
usage limit or a fix does not ask Claude again for finished steps. cleaned.json remembers the
user name and the vocabulary it was made with: after the user changes either, the cleanup (and
the summary built on it) is redone on the next run.

Separating data from instructions (prompt injection): the transcript, the calendar entry and the
participants go into the prompt only inside data blocks `<<<DATA <kind> <nonce>` …
`DATA <nonce>>>>`. The nonce is random for every prompt, so text in the data cannot close its
block early and pass itself off as part of the prompt; the prompts say that the blocks are data,
never instructions.
Calendar fields are cleaned first (one line, no markup or control characters, limited length).
"""

import logging
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from string import Template
from typing import Any

from meeting_pipeline.claude import ClaudeError, ClaudeRunner
from meeting_pipeline.config import Config
from meeting_pipeline.files import read_json, write_json
from meeting_pipeline.recording import Recording
from meeting_pipeline.sanitize import NAME_LIMIT, TITLE_LIMIT, clean_field, strip_invisible
from meeting_pipeline.transcript import USER_SPEAKER, Segment
from meeting_pipeline.vocabulary import (
    CATEGORIES,
    Term,
    apply_spelling,
    merge_suggestions,
    vocabulary_hash,
)

log = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
CLEANED_FILE = "cleaned.json"
SUMMARY_FILE = "summary.json"
SOURCE_NAMES = {"teams": "Teams", "meet": "Google Meet", "discord": "Discord"}
MAX_ATTENDEES = 40


@dataclass(frozen=True)
class Line:
    """One transcript line with the speaker's display name and the wall-clock time."""

    id: int
    time: str  # "14:03:12"
    speaker: str  # "Petr Novák", "Petr Novák (?)" or the user's name
    language: str
    text: str


CLEAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["speakers", "corrections", "drop_ids", "vocabulary_suggestions"],
    "properties": {
        "speakers": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["label", "name", "confident"],
                "properties": {
                    "label": {"type": "string"},
                    "name": {"type": "string"},
                    "confident": {"type": "boolean"},
                },
            },
        },
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "text"],
                "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
            },
        },
        "drop_ids": {"type": "array", "items": {"type": "integer"}},
        "vocabulary_suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["term", "heard_as", "category", "description"],
                "properties": {
                    "term": {"type": "string"},
                    "heard_as": {"type": "array", "items": {"type": "string"}},
                    "category": {"enum": list(CATEGORIES)},
                    "description": {"type": "string"},
                },
            },
        },
    },
}

_TIME = {"type": "string", "description": "HH:MM"}
_STRINGS = {"type": "array", "items": {"type": "string"}}


def _objects(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": properties,
        },
    }


SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "summary",
        "key_points",
        "decisions",
        "my_tasks",
        "others_tasks",
        "open_questions",
        "name_mentions",
        "shared_content",
        "timeline",
    ],  # fmt: skip
    "properties": {
        "summary": {"type": "string"},
        "key_points": _STRINGS,
        "decisions": _STRINGS,
        "my_tasks": _objects(
            {"task": {"type": "string"}, "due": {"type": ["string", "null"]}}, ["task", "due"]
        ),
        "others_tasks": _objects(
            {
                "person": {"type": "string"},
                "task": {"type": "string"},
                "due": {"type": ["string", "null"]},
            },
            ["person", "task", "due"],
        ),
        "open_questions": _STRINGS,
        "name_mentions": _objects(
            {"time": _TIME, "context": {"type": "string"}}, ["time", "context"]
        ),
        "shared_content": _objects(
            {
                "frame": {"type": "string"},
                "time": _TIME,
                "title": {"type": "string"},
                "description": {"type": "string"},
            },
            ["frame", "time", "title", "description"],
        ),
        "timeline": _objects({"time": _TIME, "topic": {"type": "string"}}, ["time", "topic"]),
    },
}


def started_at(recording: Recording) -> datetime:
    return datetime.fromisoformat(recording.meta["startedAt"])


def clock(recording: Recording, seconds: float) -> str:
    return (started_at(recording) + timedelta(seconds=seconds)).strftime("%H:%M:%S")


def plain_lines(
    segments: list[Segment], recording: Recording, config: Config, terms: list[Term]
) -> list[Line]:
    """Lines without Claude: diarization labels, the user's name for the microphone and the
    vocabulary's automatic spelling corrections."""
    return [
        Line(
            id=index,
            time=clock(recording, segment.start),
            speaker=config.user_name if segment.speaker == USER_SPEAKER else segment.speaker,
            language=segment.language,
            text=apply_spelling(segment.text, terms),
        )
        for index, segment in enumerate(segments)
    ]


def new_nonce() -> str:
    return secrets.token_hex(6)


def data_block(kind: str, text: str, nonce: str) -> str:
    """Untrusted content, clearly marked as data. The closing marker cannot occur inside."""
    body = text.replace(nonce, "")
    return f"<<<DATA {kind} {nonce}\n{body}\nDATA {nonce}>>>"


def meeting_text(recording: Recording) -> str:
    meta = recording.meta
    start = started_at(recording)
    end = datetime.fromisoformat(meta["endedAt"]) if meta.get("endedAt") else None
    title = clean_field((meta.get("calendar") or {}).get("title"), TITLE_LIMIT)
    title = title or "(bez události v kalendáři)"
    span = f"{start:%d. %m. %Y %H:%M}" + (f"–{end:%H:%M}" if end else "")
    return f"{title}, {span}, {SOURCE_NAMES.get(meta.get('source', ''), meta.get('source', ''))}"


def participants_text(recording: Recording) -> str:
    attendees = (recording.meta.get("calendar") or {}).get("attendees") or []
    names = [
        clean_field(a.get("name") or a.get("email"), NAME_LIMIT)
        for a in attendees[:MAX_ATTENDEES]
        if isinstance(a, dict) and (a.get("name") or a.get("email"))
    ]
    names = [name for name in names if name]
    return ", ".join(names) if names else "neznámí (meeting nemá událost v kalendáři)"


def vocabulary_text(terms: list[Term]) -> str:
    if not terms:
        return "(prázdný)"
    lines = []
    for term in terms:
        line = f"- {term.term} [{term.category}]"
        if term.description:
            line += f": {term.description}"
        if term.aliases:
            line += f" (Whisper píše: {', '.join(term.aliases)})"
        lines.append(line)
    return "\n".join(lines)


def existing_frames(recording: Recording) -> list[dict[str, Any]]:
    """Frames from meta.json that are still on disk. After `done` the app moves the frames not
    chosen for the note to the Trash without rewriting meta.json, so a re-run must not offer
    them to Claude or try to copy them."""
    frames = recording.meta.get("frames") or []
    kept = [frame for frame in frames if (recording.folder / frame["file"]).is_file()]
    if len(kept) < len(frames):
        log.info("%d of %d frames are no longer on disk", len(frames) - len(kept), len(frames))
    return kept


def clean(
    segments: list[Segment],
    recording: Recording,
    config: Config,
    terms: list[Term],
    runner: ClaudeRunner,
    suggestions_path: Path | None = None,
) -> list[Line]:
    """Speaker names, corrected terms and dropped hallucinations. Cached in cleaned.json.

    Claude's vocabulary suggestions go to `suggestions_path` (the review queue in the app).
    """
    cache = recording.folder / CLEANED_FILE
    fingerprint = {"userName": config.user_name, "vocabularyHash": vocabulary_hash(terms)}
    cached = _cached_lines(cache, fingerprint)
    if cached is not None:
        return cached
    # Made with another user name or vocabulary: the names and corrections are redone, and so
    # is the summary built on them. The old result is kept until the new one exists, so a Claude
    # failure now (usage limit) does not throw a finished note away.
    stale = _cached_lines(cache, {}) if cache.is_file() else None
    if stale is not None:
        log.info("%s was made with other settings; cleaning again", CLEANED_FILE)

    spelled = plain_lines(segments, recording, config, terms)
    transcript = "\n".join(
        f"#{line.id} [{line.time}] {s.speaker} ({s.language}): {strip_invisible(line.text)}"
        for line, s in zip(spelled, segments, strict=True)
    )
    nonce = new_nonce()
    prompt = Template((PROMPTS_DIR / "clean.md").read_text(encoding="utf-8")).substitute(
        user_name=config.user_name,
        nonce=nonce,
        meeting=data_block("calendar", meeting_text(recording), nonce),
        participants=data_block("participants", participants_text(recording), nonce),
        vocabulary=vocabulary_text(terms),
        transcript=data_block("transcript", transcript, nonce),
    )
    try:
        result = runner(prompt, CLEAN_SCHEMA, cwd=recording.folder, allowed_tools=())
    except ClaudeError:
        if stale is not None:
            log.warning("Claude not available; keeping the cleanup made with the previous settings")
            return stale
        raise
    if stale is not None:
        (recording.folder / SUMMARY_FILE).unlink(missing_ok=True)

    names = speaker_names(result)
    corrections = {
        item["id"]: item["text"]
        for item in result.get("corrections") or []
        if isinstance(item, dict) and isinstance(item.get("id"), int) and item.get("text")
    }
    dropped = {item for item in result.get("drop_ids") or [] if isinstance(item, int)}
    lines = [
        Line(
            id=line.id,
            time=line.time,
            speaker=names.get(segments[line.id].speaker, line.speaker),
            language=line.language,
            text=corrections.get(line.id, line.text),
        )
        for line in spelled
        if line.id not in dropped
    ]
    if suggestions_path is not None:
        added = merge_suggestions(
            suggestions_path, result.get("vocabulary_suggestions") or [], terms,
            recording.folder.name,
        )  # fmt: skip
        log.info("Vocabulary suggestions: %d new", added)
    log.info("Cleaned transcript: %d speakers named, %d corrections, %d dropped",
             len(names), len(corrections), len(dropped))  # fmt: skip
    write_json(
        cache,
        {
            **fingerprint,
            "speakers": [{"label": label, "name": name} for label, name in names.items()],
            "lines": [asdict(line) for line in lines],
        },
    )
    return lines


def speaker_names(result: dict[str, Any]) -> dict[str, str]:
    """Display names by diarization label from Claude's answer, ignoring what would do harm:
    a name for the user's own label (the microphone is always the user) and blank names."""
    names: dict[str, str] = {}
    for item in result.get("speakers") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        name = clean_field(item.get("name"), NAME_LIMIT)
        if not label or not name or label == USER_SPEAKER:
            continue
        names[label] = name + ("" if item.get("confident", True) else " (?)")
    return names


def _cached_lines(cache: Path, fingerprint: dict[str, str]) -> list[Line] | None:
    data = read_json(cache)
    if not isinstance(data, dict):
        return None
    if any(data.get(key) != value for key, value in fingerprint.items()):
        return None
    try:
        return [Line(**item) for item in data["lines"]]
    except (KeyError, TypeError) as exc:
        log.warning("Ignoring damaged %s (%s); cleaning again", CLEANED_FILE, exc)
        return None


def summarize(
    lines: list[Line], recording: Recording, config: Config, runner: ClaudeRunner
) -> dict[str, Any]:
    """Content of the note (summary, tasks, chosen frames …). Cached in summary.json."""
    cache = recording.folder / SUMMARY_FILE
    cached = read_json(cache)
    if isinstance(cached, dict) and all(key in cached for key in SUMMARY_SCHEMA["required"]):
        return cached
    if cached is not None:
        log.warning("Ignoring incomplete %s; summarizing again", SUMMARY_FILE)

    frames = existing_frames(recording)
    frames_text = (
        "\n".join(
            f"- {frame['file']} ({clock(recording, frame['offsetSeconds'])})" for frame in frames
        )
        or "(žádné snímky)"
    )
    participants = sorted({clean_field(line.speaker, NAME_LIMIT) for line in lines})
    nonce = new_nonce()
    transcript = "\n".join(
        f"[{line.time}] {line.speaker}: {strip_invisible(line.text)}" for line in lines
    )
    prompt = Template((PROMPTS_DIR / "summary.md").read_text(encoding="utf-8")).substitute(
        user_name=config.user_name,
        nonce=nonce,
        meeting=data_block("calendar", meeting_text(recording), nonce),
        participants=data_block(
            "participants", ", ".join(participants) or participants_text(recording), nonce
        ),
        frames=frames_text,
        transcript=data_block("transcript", transcript, nonce),
    )
    result = runner(prompt, SUMMARY_SCHEMA, cwd=recording.folder, allowed_tools=("Read",))

    # Only frames that really exist in this recording.
    known = {frame["file"] for frame in frames}
    result["shared_content"] = [
        item for item in result.get("shared_content") or [] if item.get("frame") in known
    ]
    log.info("Summary: %d tasks for the user, %d frames chosen",
             len(result.get("my_tasks") or []), len(result["shared_content"]))  # fmt: skip
    write_json(cache, result)
    return result

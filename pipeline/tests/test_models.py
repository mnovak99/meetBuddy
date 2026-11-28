"""mlx-whisper is replaced by a fake module: the real one needs the model download."""

import sys
import types

import pytest
from conftest import silence

from meeting_pipeline import models
from meeting_pipeline.models import WHISPER_MODEL, WHISPER_REVISIONS, ModelError, transcribe


def test_whisper_model_is_passed_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake(samples, **kwargs):
        seen.update(kwargs)
        return {"language": "cs", "segments": [{"start": 0, "end": 1, "text": " Ahoj "}]}

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=fake))

    language, segments = transcribe(
        silence(1), initial_prompt=None, language=None, model="mlx-community/whisper-small"
    )

    assert language == "cs"
    assert [s.text for s in segments] == ["Ahoj"]
    assert seen["path_or_hf_repo"] == "mlx-community/whisper-small"


def test_whisper_errors_become_model_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=explode))

    with pytest.raises(ModelError, match=r"Whisper \(mlx-community/x\) failed: RuntimeError: boom"):
        transcribe(silence(1), initial_prompt=None, language=None, model="mlx-community/x")


def test_default_whisper_model_is_loaded_at_its_pinned_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def fake_download(repo_id, revision=None):
        seen.update(repo_id=repo_id, revision=revision)
        return "/cache/whisper-pinned"

    def fake(samples, **kwargs):
        seen.update(path=kwargs["path_or_hf_repo"])
        return {"language": "cs", "segments": []}

    monkeypatch.setitem(
        sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=fake_download)
    )
    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=fake))
    models.whisper_path.cache_clear()

    transcribe(silence(1), initial_prompt=None, language=None, model=WHISPER_MODEL)
    models.whisper_path.cache_clear()

    assert seen == {
        "repo_id": WHISPER_MODEL,
        "revision": WHISPER_REVISIONS[WHISPER_MODEL],
        "path": "/cache/whisper-pinned",
    }

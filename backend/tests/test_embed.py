"""Embedding cache location. The model itself is not downloaded."""

import os
from pathlib import Path

import fastembed

from app import embed


def test_relative_cache_path_stays_inside_the_backend(monkeypatch):
    monkeypatch.setenv(embed.CACHE_ENV, ".cache/fastembed")
    path = embed.cache_dir()
    backend = Path(embed.__file__).resolve().parents[1]
    assert path == backend / ".cache" / "fastembed"
    assert path.is_dir()
    assert os.environ[embed.CACHE_ENV] == str(path)


def test_absolute_cache_path_is_kept(monkeypatch, tmp_path):
    target = tmp_path / "models"
    monkeypatch.setenv(embed.CACHE_ENV, str(target))
    assert embed.cache_dir() == target
    assert target.is_dir()


def test_warm_up_loads_the_configured_model_once(monkeypatch, tmp_path):
    monkeypatch.setenv(embed.CACHE_ENV, str(tmp_path / "fastembed"))
    created = []

    class Fake:
        def __init__(self, model_name, cache_dir=None, **kwargs):
            created.append((model_name, cache_dir))

    monkeypatch.setattr(fastembed, "TextEmbedding", Fake)
    previous = embed._model
    embed._model = None
    try:
        embed.warm_up()
        embed.warm_up()
    finally:
        embed._model = previous
    assert len(created) == 1
    assert created[0][0] == embed.get_settings().embedding_model
    assert created[0][1] == str(tmp_path / "fastembed")

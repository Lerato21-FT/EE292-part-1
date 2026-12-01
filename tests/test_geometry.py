"""Each measurement geometry is one complete record, and the API publishes it."""

import asyncio
import dataclasses
import os
from pathlib import Path
from typing import get_args

import httpx
import pytest

from app import api
from app.dataset_store import DatasetStore
from app.models import Geometry, GeometryInfo
from app.pipeline import GEOMETRIES, analyze_dataset, geometry_info, resolve_analysis_settings

# Fields that may legitimately be None for a geometry that has no linewidth seed.
OPTIONAL_FIELDS = {"default_initial_linewidth_pp_oe"}


def test_there_is_exactly_one_record_per_geometry():
    assert set(GEOMETRIES) == set(get_args(Geometry))
    for key, record in GEOMETRIES.items():
        assert record.key == key


@pytest.mark.parametrize("key", get_args(Geometry))
def test_every_geometry_record_is_complete(key: str):
    record = GEOMETRIES[key]
    for field in dataclasses.fields(record):
        value = getattr(record, field.name)
        if field.name in OPTIONAL_FIELDS:
            continue
        assert value is not None, field.name
        if isinstance(value, str | tuple):
            assert len(value) > 0, field.name
    assert record.min_initial_perpendicular_field_t < record.max_initial_perpendicular_field_t
    assert (
        record.min_initial_perpendicular_field_t
        <= record.default_initial_perpendicular_field_t
        <= record.max_initial_perpendicular_field_t
    )
    assert (record.default_initial_linewidth_pp_oe is not None) == record.uses_linewidth_seed
    assert record.equation_mathml.startswith("<math") and record.equation_mathml.endswith("</math>")
    for bound in record.parameter_bounds:
        assert bound.lower < bound.upper, bound.name
    for title, text in record.model_scope:
        assert title and text


@pytest.mark.parametrize("key", get_args(Geometry))
def test_settings_follow_the_geometry_record(key: str):
    record = GEOMETRIES[key]
    field, linewidth = resolve_analysis_settings(key, None, None)
    assert field == record.default_initial_perpendicular_field_t
    assert linewidth == record.default_initial_linewidth_pp_oe
    resolve_analysis_settings(key, record.min_initial_perpendicular_field_t, None)
    with pytest.raises(ValueError, match="between"):
        resolve_analysis_settings(key, record.min_initial_perpendicular_field_t - 0.01, None)
    with pytest.raises(ValueError, match="between"):
        resolve_analysis_settings(key, record.max_initial_perpendicular_field_t + 0.01, None)


def test_analysis_carries_its_geometry_record():
    result = analyze_dataset(Path(os.environ["FMR_DATA_DIR"]))
    assert result["geometry_info"] == geometry_info("in_plane")
    assert result["kittel_fit"]["equation"] == GEOMETRIES["in_plane"].equation


def test_api_publishes_every_geometry_record(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        api, "DATASET_STORE", DatasetStore(Path(os.environ["FMR_DATA_DIR"]), tmp_path)
    )

    async def fetch():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        ) as client:
            return await client.get("/api/geometries"), await client.get("/api/analysis")

    geometries, analysis = asyncio.run(fetch())
    assert geometries.status_code == 200
    published = {item["geometry"]: GeometryInfo.model_validate(item) for item in geometries.json()}
    assert set(published) == set(get_args(Geometry))
    for key, info in published.items():
        assert info.model_dump() == geometry_info(key)
    assert analysis.json()["geometry_info"] == geometry_info("in_plane")

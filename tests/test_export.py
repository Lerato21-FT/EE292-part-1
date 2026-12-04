"""CSV and ZIP downloads must carry exactly the numbers the analysis and trace APIs return."""

import asyncio
import csv
import io
import os
import zipfile
from pathlib import Path

import httpx
import pytest
from test_out_of_plane import write_perpendicular_dataset

from app import api
from app.dataset_store import DatasetStore
from app.export import safe_filename


def parse_export(text: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Split an exported CSV into its `# key: value` header and its data rows."""
    lines = text.splitlines()
    header = {}
    for line in lines:
        if not line.startswith("# "):
            break
        key, _, value = line[2:].partition(": ")
        header[key] = value
    return header, list(csv.DictReader(lines[len(header) :]))


def number(cell: str) -> float | None:
    """Read a numeric cell; an empty cell means unavailable."""
    return None if cell == "" else float(cell)


def run(scenario) -> None:
    """Run an async scenario against the app in-process."""

    async def wrapper() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        ) as client:
            await scenario(client)

    asyncio.run(wrapper())


@pytest.fixture
def bundled_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the bundled demo dataset from a fresh store."""
    store = DatasetStore(Path(os.environ["FMR_DATA_DIR"]), tmp_path)
    monkeypatch.setattr(api, "DATASET_STORE", store)


@pytest.fixture
def perpendicular_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Files for an out-of-plane dataset with known g = 2.12 and α = 0.0002."""
    store = DatasetStore(Path(os.environ["FMR_DATA_DIR"]), tmp_path / "store")
    monkeypatch.setattr(api, "DATASET_STORE", store)
    directory = write_perpendicular_dataset(tmp_path)
    return [("files", (p.name, p.read_bytes(), "text/csv")) for p in sorted(directory.iterdir())]


def test_points_csv_matches_analysis_api_with_exclusions(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        first_id = (await client.get("/api/analysis")).json()["measurements"][0]["measurement_id"]
        params = {"excluded_measurement_ids": first_id}
        analysis = (await client.get("/api/analysis", params=params)).json()
        response = await client.get("/api/export/points.csv", params=params)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]
        assert "fmr-points-in_plane.csv" in response.headers["content-disposition"]
        header, rows = parse_export(response.text)
        assert header["table"] == "points"
        assert header["geometry"] == "in_plane"
        assert header["excluded_measurement_ids"] == first_id
        assert header["included_measurement_count"] == "48"
        assert len(rows) == len(analysis["measurements"]) == 49
        for row, point in zip(rows, analysis["measurements"], strict=True):
            assert row["measurement_id"] == point["measurement_id"]
            for key in ("frequency_ghz", "resonance_field_oe", "linewidth_pp_oe"):
                assert number(row[key]) == point[key]  # full precision, no rounding
            assert row["excluded"] == ("true" if point["excluded"] else "false")

    run(scenario)


def test_figure_csvs_hold_measured_points_and_the_fit_curves(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        analysis = (await client.get("/api/analysis")).json()
        for table, fit_key, value_key, curve_key in (
            ("kittel", "kittel_fit", "resonance_field_oe", "field_oe"),
            ("linewidth", "linewidth_fit", "linewidth_pp_oe", "linewidth_pp_oe"),
        ):
            _, rows = parse_export((await client.get(f"/api/export/{table}.csv")).text)
            measured = [row for row in rows if row["series"] == "measured"]
            fit = [row for row in rows if row["series"] == "fit"]
            assert [number(row[value_key]) for row in measured] == [
                point[value_key] for point in analysis["measurements"]
            ]
            curve = analysis[fit_key]["curve"]
            assert len(fit) == len(curve) > 0
            assert [(number(r["frequency_ghz"]), number(r[value_key])) for r in fit] == [
                (point["frequency_ghz"], point[curve_key]) for point in curve
            ]

    run(scenario)


def test_parameters_csv_reports_known_answer(perpendicular_upload) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        upload = await client.post(
            "/api/datasets?geometry=out_of_plane", files=perpendicular_upload
        )
        assert upload.status_code == 200, upload.text
        analysis = (await client.get("/api/analysis")).json()
        response = await client.get("/api/export/parameters.csv")
        assert "fmr-parameters-out_of_plane.csv" in response.headers["content-disposition"]
        header, rows = parse_export(response.text)
        assert header["geometry"] == "out_of_plane"
        values = {row["parameter"]: row for row in rows}
        assert number(values["g_factor"]["value"]) == pytest.approx(2.12, abs=0.001)
        assert number(values["damping"]["value"]) == pytest.approx(0.0002, rel=0.01)
        assert number(values["g_factor"]["sigma"]) == analysis["kittel_fit"]["g_factor_sigma"]
        assert number(values["effective_perpendicular_field"]["value"]) == pytest.approx(-0.4)
        assert values["fourfold_field"]["value"] == ""

    run(scenario)


def test_unavailable_fits_export_points_with_empty_curves_and_reasons(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        ids = [
            p["measurement_id"] for p in (await client.get("/api/analysis")).json()["measurements"]
        ]
        params = [("excluded_measurement_ids", i) for i in ids[:-3]]
        header, rows = parse_export(
            (await client.get("/api/export/kittel.csv", params=params)).text
        )
        assert "at least four" in header["fit_error"]
        assert {row["series"] for row in rows} == {"measured"}
        header, rows = parse_export(
            (await client.get("/api/export/parameters.csv", params=params)).text
        )
        assert rows == []
        assert "at least four" in header["fit_error"]

    run(scenario)


def test_trace_csv_holds_raw_samples_and_the_fit(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        first_id = (await client.get("/api/measurements")).json()[0]["measurement_id"]
        trace = (await client.get(f"/api/measurements/{first_id}")).json()
        response = await client.get(f"/api/export/traces/{first_id}")
        assert response.status_code == 200, response.text
        assert safe_filename(f"fmr-trace-{first_id}") in response.headers["content-disposition"]
        header, rows = parse_export(response.text)
        assert header["measurement_id"] == first_id
        assert header["low_quality"] == ("true" if trace["low_quality"] else "false")
        assert number(header["resonance_field_oe"]) == trace["resonance_field_oe"]
        assert [number(row["field_oe"]) for row in rows] == trace["field_oe"]
        assert [number(row["signal"]) for row in rows] == trace["signal"]
        assert [number(row["fit_signal"]) for row in rows] == trace["fit_signal"]

    run(scenario)


def test_failed_trace_fit_exports_raw_samples_with_empty_fit(
    perpendicular_upload, tmp_path: Path
) -> None:
    flat = "sample-OOP-12000MHz-flat-field.csv"

    async def scenario(client: httpx.AsyncClient) -> None:
        files = [("files", (flat, b"100,1\n" * 8, "text/csv")), *perpendicular_upload]
        assert (await client.post("/api/datasets?geometry=out_of_plane", files=files)).is_success
        header, rows = parse_export((await client.get(f"/api/export/traces/{flat}")).text)
        assert "distinct" in header["extraction_error"]
        assert [row["fit_signal"] for row in rows] == [""] * 8
        assert [number(row["field_oe"]) for row in rows] == [100.0] * 8

    run(scenario)


def test_bundle_zip_holds_every_table_and_every_trace(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        measurements = (await client.get("/api/measurements")).json()
        params = {"excluded_measurement_ids": measurements[1]["measurement_id"]}
        response = await client.get("/api/export/bundle.zip", params=params)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        assert "fmr-export-in_plane.zip" in response.headers["content-disposition"]
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        names = set(archive.namelist())
        assert {"points.csv", "kittel.csv", "linewidth.csv", "parameters.csv", "README.txt"} <= (
            names
        )
        traces = {name for name in names if name.startswith("traces/")}
        assert len(traces) == len(measurements) == 49
        header, _ = parse_export(archive.read("points.csv").decode())
        assert header["excluded_measurement_ids"] == measurements[1]["measurement_id"]
        first = measurements[0]["measurement_id"]
        trace = (await client.get(f"/api/measurements/{first}")).json()
        _, rows = parse_export(archive.read(f"traces/{safe_filename(first)}").decode())
        assert [number(row["fit_signal"]) for row in rows] == trace["fit_signal"]

    run(scenario)


def test_export_rejects_invalid_requests(bundled_store) -> None:
    async def scenario(client: httpx.AsyncClient) -> None:
        for url, params in (
            ("/api/export/points.csv", {"excluded_measurement_ids": "missing.csv"}),
            ("/api/export/bundle.zip", {"excluded_measurement_ids": "missing.csv"}),
            ("/api/export/points.csv", {"initial_perpendicular_field_t": "5"}),
            ("/api/export/unknown.csv", {}),
        ):
            response = await client.get(url, params=params)
            assert response.status_code == 422, (url, response.text)
        missing = await client.get("/api/export/traces/missing.csv")
        assert missing.status_code == 404
        assert "/data" not in missing.text

    run(scenario)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("sweep-5GHz.csv", "sweep-5GHz.csv"),
        ('a"b\r\nc.csv', "a_b__c.csv"),
        ("../../etc", "_.._etc.csv"),
        ("", "measurement.csv"),
    ],
)
def test_download_names_are_safe(name: str, expected: str) -> None:
    assert safe_filename(name) == expected


def test_text_cells_cannot_run_as_spreadsheet_formulas(perpendicular_upload) -> None:
    formula = "=HYPERLINK(x)-OOP-12000MHz.csv"

    async def scenario(client: httpx.AsyncClient) -> None:
        files = [("files", (formula, b"100,1\n" * 8, "text/csv")), *perpendicular_upload]
        assert (await client.post("/api/datasets?geometry=out_of_plane", files=files)).is_success
        _, rows = parse_export((await client.get("/api/export/points.csv")).text)
        cells = [row["measurement_id"] for row in rows]
        assert f"'{formula}" in cells
        assert not any(cell.startswith("=") for row in rows for cell in row.values())

    run(scenario)

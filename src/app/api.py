"""FastAPI routes and static app hosting."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from app.dataset_store import DatasetStore
from app.export import ExportTable, analysis_table_csv, export_bundle, safe_filename, trace_csv
from app.models import (
    AnalysisResponse,
    DatasetUploadResponse,
    Geometry,
    GeometryInfo,
    MeasurementSummary,
    TraceResponse,
)
from app.pipeline import (
    GEOMETRIES,
    MeasurementNotFoundError,
    analyze_dataset,
    analyze_trace,
    geometry_info,
    list_measurement_files,
    resolve_analysis_settings,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIRECTORY = Path(os.environ.get("FMR_DATA_DIR", PROJECT_ROOT / "broadband_100"))
WEB_DIRECTORY = Path(__file__).resolve().parents[1] / "web"
DATASET_STORE = DatasetStore(DATA_DIRECTORY)

app = FastAPI(
    title="FMR Measurement Visualizer",
    description="Analyze field-swept lock-in ferromagnetic resonance measurements.",
    version="0.1.0",
)


@app.get("/api/geometries", response_model=list[GeometryInfo])
def get_geometries() -> list[GeometryInfo]:
    """Describe every measurement geometry: model, equation, ranges, defaults and labels."""
    return [GeometryInfo.model_validate(geometry_info(key)) for key in GEOMETRIES]


@app.get("/api/measurements", response_model=list[MeasurementSummary])
def get_measurements() -> list[MeasurementSummary]:
    """List available frequency sweeps."""
    with DATASET_STORE.active_directory() as directory:
        try:
            files = list_measurement_files(directory)
        except ValueError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return [
        MeasurementSummary(
            measurement_id=filename,
            filename=filename,
            frequency_ghz=frequency_ghz,
        )
        for filename, frequency_ghz in files
    ]


@app.post("/api/datasets", response_model=DatasetUploadResponse)
def upload_dataset(
    files: Annotated[list[UploadFile], File()],
    geometry: Geometry = "in_plane",
    initial_perpendicular_field_t: float | None = Query(
        default=None, ge=-2, le=2, allow_inf_nan=False
    ),
    initial_linewidth_pp_oe: float | None = Query(
        default=None, gt=0, le=10000, allow_inf_nan=False
    ),
) -> DatasetUploadResponse:
    """Validate and activate uploaded CSV measurements."""
    try:
        uploads = [(upload.filename or "", upload.file) for upload in files]
        measurement_count = DATASET_STORE.replace_from_upload(
            uploads,
            geometry=geometry,
            initial_perpendicular_field_t=initial_perpendicular_field_t,
            initial_linewidth_pp_oe=initial_linewidth_pp_oe,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    finally:
        for upload in files:
            upload.file.close()
    return DatasetUploadResponse(measurement_count=measurement_count, geometry=geometry)


def _trace_result(measurement_id: str, initial_linewidth_pp_oe: float | None) -> dict:
    """Analyze one sweep of the active dataset, mapping pipeline errors to HTTP errors."""
    with DATASET_STORE.active_analysis() as (directory, geometry, _, stored_linewidth):
        try:
            requested = (
                initial_linewidth_pp_oe if initial_linewidth_pp_oe is not None else stored_linewidth
            )
            _, linewidth = resolve_analysis_settings(geometry, None, requested)
            return analyze_trace(directory, measurement_id, linewidth)
        except MeasurementNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error


@app.get("/api/measurements/{measurement_id}", response_model=TraceResponse)
def get_measurement_trace(
    measurement_id: str,
    initial_linewidth_pp_oe: float | None = Query(
        default=None, gt=0, le=10000, allow_inf_nan=False
    ),
) -> TraceResponse:
    """Return one raw trace and the backend-fitted resonance line."""
    return TraceResponse.model_validate(_trace_result(measurement_id, initial_linewidth_pp_oe))


@dataclass(frozen=True)
class AnalysisRequest:
    """Validated analysis settings shared by `/api/analysis` and the table exports."""

    geometry: Geometry | None
    excluded_measurement_ids: list[str] | None
    initial_perpendicular_field_t: float | None
    initial_linewidth_pp_oe: float | None


def analysis_request(
    geometry: Geometry | None = None,
    excluded_measurement_ids: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=255)]] | None,
        Query(max_length=1000),
    ] = None,
    initial_perpendicular_field_t: float | None = Query(
        default=None, ge=-2, le=2, allow_inf_nan=False
    ),
    initial_linewidth_pp_oe: float | None = Query(
        default=None, gt=0, le=10000, allow_inf_nan=False
    ),
) -> AnalysisRequest:
    """Validate the analysis query parameters at the API boundary."""
    return AnalysisRequest(
        geometry, excluded_measurement_ids, initial_perpendicular_field_t, initial_linewidth_pp_oe
    )


def _analysis_arguments(
    request: AnalysisRequest, stored: tuple[Geometry, float | None, float | None]
) -> dict:
    """Fill unset settings from the active dataset when the geometry is unchanged."""
    stored_geometry, stored_field, stored_linewidth = stored
    selected_geometry = request.geometry or stored_geometry
    field = request.initial_perpendicular_field_t
    linewidth = request.initial_linewidth_pp_oe
    if selected_geometry == stored_geometry:
        field = stored_field if field is None else field
        linewidth = stored_linewidth if linewidth is None else linewidth
    return {
        "initial_perpendicular_field_t": field,
        "geometry": selected_geometry,
        "initial_linewidth_pp_oe": linewidth,
        "excluded_measurement_ids": request.excluded_measurement_ids,
    }


def _run_analysis(request: AnalysisRequest) -> dict:
    """Analyze the active dataset, mapping invalid settings to HTTP 422."""
    with DATASET_STORE.active_analysis() as (directory, *stored):
        try:
            return analyze_dataset(directory, **_analysis_arguments(request, tuple(stored)))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error


def _download(content: str | bytes, media_type: str, filename: str) -> Response:
    """Return content as a file download under a server-built, safe filename."""
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/analysis", response_model=AnalysisResponse)
def get_analysis(
    request: Annotated[AnalysisRequest, Depends(analysis_request)],
) -> AnalysisResponse:
    """Extract all sweeps and fit both models using the same included measurements."""
    return AnalysisResponse.model_validate(_run_analysis(request))


@app.get("/api/export/bundle.zip", response_class=Response)
def export_all(request: Annotated[AnalysisRequest, Depends(analysis_request)]) -> Response:
    """Download every table and every raw trace with its fit, as CSV files in one ZIP."""
    with DATASET_STORE.active_analysis() as (directory, *stored):
        arguments = _analysis_arguments(request, tuple(stored))
        try:
            content = export_bundle(directory, **arguments)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    return _download(content, "application/zip", f"fmr-export-{arguments['geometry']}.zip")


@app.get("/api/export/traces/{measurement_id}", response_class=Response)
def export_trace(
    measurement_id: str,
    initial_linewidth_pp_oe: float | None = Query(
        default=None, gt=0, le=10000, allow_inf_nan=False
    ),
) -> Response:
    """Download one raw sweep and its fitted derivative line as CSV."""
    trace = _trace_result(measurement_id, initial_linewidth_pp_oe)
    filename = safe_filename(f"fmr-trace-{trace['measurement_id']}")
    return _download(trace_csv(trace), "text/csv; charset=utf-8", filename)


@app.get("/api/export/{table}.csv", response_class=Response)
def export_table(
    table: ExportTable, request: Annotated[AnalysisRequest, Depends(analysis_request)]
) -> Response:
    """Download one analysis table (points, kittel, linewidth or parameters) as CSV."""
    analysis = _run_analysis(request)
    filename = f"fmr-{table}-{analysis['geometry']}.csv"
    return _download(analysis_table_csv(analysis, table), "text/csv; charset=utf-8", filename)


app.mount("/vendor", StaticFiles(directory="/vendor"), name="vendor")
app.mount("/", StaticFiles(directory=WEB_DIRECTORY, html=True), name="web")

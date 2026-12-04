"""Write finished analyses and traces as CSV text, and bundle them into one ZIP.

Nothing here fits or converts anything: every number comes from `pipeline.py`
(`analyze_dataset` and `analyze_trace`) and is written at full precision. Each CSV
starts with `#` comment lines that record what was exported and with which settings,
followed by one row of column names and the data rows.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.models import Geometry
from app.pipeline import analyze_dataset, analyze_trace, list_measurement_files

Result = dict[str, Any]
"""A finished `analyze_dataset` or `analyze_trace` result."""

ExportTable = Literal["points", "kittel", "linewidth", "parameters"]
EXPORT_TABLES: tuple[ExportTable, ...] = ("points", "kittel", "linewidth", "parameters")

APP_NAME = "FMR Measurement Visualizer"
# Spreadsheet programs run text cells that start with these characters as formulas.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_UNSAFE_FILENAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._+-]")

TABLE_DESCRIPTIONS: dict[ExportTable, str] = {
    "points": "One row per sweep: the resonance extracted from its raw trace.",
    "kittel": "Figure 1: measured resonance points (series=measured) and the Kittel fit "
    "curve (series=fit).",
    "linewidth": "Figure 2: measured linewidths (series=measured) and the linewidth fit "
    "curve (series=fit).",
    "parameters": "Fitted magnetic properties with 1-sigma standard errors.",
}


def _cell(value: object) -> str:
    """Format one data cell: full-precision floats, lower-case booleans, empty for None."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, int):
        return str(value)
    text = str(value)
    return f"'{text}" if text.startswith(_FORMULA_PREFIXES) else text


def _comment(value: object) -> str:
    """Format one header value and keep it on one line, whatever a filename holds."""
    if isinstance(value, bool | int | float) or value is None:
        return _cell(value)
    return " ".join(str(value).split())


def _write_csv(
    header: Sequence[tuple[str, object]],
    columns: Sequence[str],
    rows: Iterable[Sequence[object]],
) -> str:
    """Return `# key: value` lines, the column names and the data rows as CSV text."""
    buffer = io.StringIO()
    for key, value in header:
        buffer.write(f"# {key}: {_comment(value)}\n")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows([_cell(value) for value in row] for row in rows)
    return buffer.getvalue()


def _timestamp() -> str:
    """Current UTC time, to the second, in ISO 8601."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _analysis_header(
    analysis: Result, table: ExportTable, exported_utc: str
) -> list[tuple[str, object]]:
    """Header lines shared by every table built from one analysis."""
    excluded = [p["measurement_id"] for p in analysis["measurements"] if p["excluded"]]
    return [
        ("source", APP_NAME),
        ("table", table),
        ("description", TABLE_DESCRIPTIONS[table]),
        ("exported_utc", exported_utc),
        ("geometry", analysis["geometry"]),
        ("initial_perpendicular_field_t", analysis["initial_perpendicular_field_t"]),
        ("initial_linewidth_pp_oe", analysis["initial_linewidth_pp_oe"]),
        ("measurement_count", len(analysis["measurements"])),
        ("included_measurement_count", analysis["included_measurement_count"]),
        ("excluded_measurement_ids", "; ".join(excluded) if excluded else "none"),
        ("fit_error", analysis["fit_error"] or "none"),
        ("linewidth_fit_error", analysis["linewidth_fit_error"] or "none"),
    ]


POINT_COLUMNS = (
    "measurement_id",
    "filename",
    "frequency_ghz",
    "resonance_field_oe",
    "linewidth_pp_oe",
    "resonance_r_squared",
    "low_quality",
    "modulation_rms_oe",
    "modulation_pp_oe",
    "modulation_warning",
    "excluded",
    "extraction_error",
)


def _points_rows(analysis: Result) -> tuple[Sequence[str], list[list[object]]]:
    """Every field of every sweep, as `/api/analysis` returns it."""
    rows = [[point[column] for column in POINT_COLUMNS] for point in analysis["measurements"]]
    return POINT_COLUMNS, rows


def _figure_rows(
    analysis: Result, fit_key: str, value_key: str, curve_key: str
) -> tuple[Sequence[str], list[list[object]]]:
    """Measured points, then the fit curve, in one long table with a `series` column."""
    columns = ("series", "measurement_id", "frequency_ghz", value_key, "excluded")
    rows: list[list[object]] = [
        ["measured", p["measurement_id"], p["frequency_ghz"], p[value_key], p["excluded"]]
        for p in analysis["measurements"]
    ]
    fit = analysis[fit_key]
    curve = fit["curve"] if fit else []
    rows += [["fit", None, p["frequency_ghz"], p[curve_key], None] for p in curve]
    return columns, rows


def _kittel_parameter_rows(kittel: Result) -> list[list[object]]:
    """The Kittel parameters, naming any that ended at a fit bound."""
    bound = set(kittel["at_bound"])

    def note(name: str) -> str | None:
        return "at a fit bound" if name in bound else None

    fourfold_note = note("fourfold_field_t")
    if kittel["fourfold_field_t"] is None:
        fourfold_note = "not part of this geometry's model"
    rows: list[list[object]] = [
        ["g_factor", kittel["g_factor"], kittel["g_factor_sigma"], "", note("g_factor")],
        [
            "effective_perpendicular_field",
            kittel["effective_perpendicular_field_t"],
            kittel["effective_perpendicular_field_sigma_t"],
            "T",
            note("effective_perpendicular_field_t"),
        ],
        [
            "fourfold_field",
            kittel["fourfold_field_t"],
            kittel["fourfold_field_sigma_t"],
            "T",
            fourfold_note,
        ],
        ["kittel_r_squared", kittel["r_squared"], None, "", None],
        ["kittel_equation", None, None, "", kittel["equation"]],
    ]
    if kittel["mirror_effective_perpendicular_field_t"] is not None:
        mirror = "mirror solution that fits equally well"
        rows += [
            [
                "mirror_effective_perpendicular_field",
                kittel["mirror_effective_perpendicular_field_t"],
                None,
                "T",
                mirror,
            ],
            ["mirror_fourfold_field", kittel["mirror_fourfold_field_t"], None, "T", mirror],
        ]
    return rows


def _linewidth_parameter_rows(linewidth: Result) -> list[list[object]]:
    """The linewidth fit and damping, with the reasons α is not established, if any."""
    concerns = "; ".join(linewidth["damping_concerns"]) or None
    return [
        [
            "linewidth_slope",
            linewidth["slope_oe_per_ghz"],
            linewidth["slope_sigma_oe_per_ghz"],
            "Oe/GHz",
            None,
        ],
        [
            "inhomogeneous_linewidth",
            linewidth["intercept_oe"],
            linewidth["intercept_sigma_oe"],
            "Oe",
            None,
        ],
        ["damping", linewidth["damping"], linewidth["damping_sigma"], "", concerns],
        ["damping_resolved", linewidth["damping_resolved"], None, "", None],
        ["damping_established", linewidth["damping_established"], None, "", None],
        ["linewidth_r_squared", linewidth["r_squared"], None, "", None],
        ["linewidth_equation", None, None, "", linewidth["equation"]],
    ]


def _parameter_rows(analysis: Result) -> tuple[Sequence[str], list[list[object]]]:
    """Rows only for the fits that succeeded; the header says why any is missing."""
    rows: list[list[object]] = []
    if analysis["kittel_fit"]:
        rows += _kittel_parameter_rows(analysis["kittel_fit"])
    if analysis["linewidth_fit"]:
        rows += _linewidth_parameter_rows(analysis["linewidth_fit"])
    return ("parameter", "value", "sigma", "unit", "note"), rows


_TABLE_BUILDERS: dict[ExportTable, Callable[[Result], tuple[Sequence[str], list[list[object]]]]] = {
    "points": _points_rows,
    "kittel": lambda a: _figure_rows(a, "kittel_fit", "resonance_field_oe", "field_oe"),
    "linewidth": lambda a: _figure_rows(a, "linewidth_fit", "linewidth_pp_oe", "linewidth_pp_oe"),
    "parameters": _parameter_rows,
}


def analysis_table_csv(
    analysis: Result, table: ExportTable, exported_utc: str | None = None
) -> str:
    """Return one table of a finished `analyze_dataset` result as commented CSV text."""
    header = _analysis_header(analysis, table, exported_utc or _timestamp())
    if table == "parameters":
        header += [(f"warning_{n}", text) for n, text in enumerate(analysis["warnings"], 1)]
    columns, rows = _TABLE_BUILDERS[table](analysis)
    return _write_csv(header, columns, rows)


def trace_csv(trace: Result, exported_utc: str | None = None) -> str:
    """Return one `analyze_trace` result: raw field and signal, with the fitted signal."""
    header: list[tuple[str, object]] = [
        ("source", APP_NAME),
        ("table", "trace"),
        (
            "description",
            "Raw lock-in sweep (signal) and its fit (fit_signal): derivative Lorentzian "
            "plus linear background. fit_signal is empty when the fit failed.",
        ),
        ("exported_utc", exported_utc or _timestamp()),
        ("measurement_id", trace["measurement_id"]),
        ("frequency_ghz", trace["frequency_ghz"]),
        ("resonance_field_oe", trace["resonance_field_oe"]),
        ("linewidth_pp_oe", trace["linewidth_pp_oe"]),
        ("r_squared", trace["r_squared"]),
        ("low_quality", trace["low_quality"]),
        ("extraction_error", trace["extraction_error"] or "none"),
    ]
    fields, signal, fit = trace["field_oe"], trace["signal"], trace["fit_signal"]
    fitted = len(fit) == len(fields)
    rows = (
        [field, value, fit[index] if fitted else None]
        for index, (field, value) in enumerate(zip(fields, signal, strict=True))
    )
    return _write_csv(header, ("field_oe", "signal", "fit_signal"), rows)


def safe_filename(name: str, suffix: str = ".csv") -> str:
    """A download or archive name made only of letters, digits and `._+-`."""
    stem = name[: -len(suffix)] if name.lower().endswith(suffix) else name
    cleaned = _UNSAFE_FILENAME_CHARACTERS.sub("_", stem).lstrip(".") or "measurement"
    return f"{cleaned}{suffix}"


def _readme(analysis: Result, exported_utc: str, trace_count: int) -> str:
    """Plain-text guide to the files in the bundle."""
    lines = [
        f"{APP_NAME}: data export",
        f"Exported (UTC): {exported_utc}",
        f"Geometry: {analysis['geometry']}",
        "",
        "Summary:",
        *(f"  {_comment(sentence)}" for sentence in analysis["summary"]),
        "",
        "Files. Each CSV starts with '#' lines that describe it; most readers can skip",
        "them, for example pandas.read_csv(path, comment='#').",
        f"  points.csv      {TABLE_DESCRIPTIONS['points']}",
        f"  kittel.csv      {TABLE_DESCRIPTIONS['kittel']}",
        f"  linewidth.csv   {TABLE_DESCRIPTIONS['linewidth']}",
        f"  parameters.csv  {TABLE_DESCRIPTIONS['parameters']}",
        f"  traces/         {trace_count} files with field_oe, signal and fit_signal,",
        "                  one per sweep, excluded sweeps included.",
        "",
        "Units: fields in Oe and frequencies in GHz; parameters.csv gives fields in T.",
        "An empty cell means the value is unavailable; the '#' lines say why.",
        "Text cells that start with = + - or @ get a leading ' so that spreadsheet",
        "programs do not run them as formulas.",
    ]
    return "\n".join(lines) + "\n"


def export_bundle(
    directory: Path,
    initial_perpendicular_field_t: float | None = None,
    *,
    geometry: Geometry = "in_plane",
    initial_linewidth_pp_oe: float | None = None,
    excluded_measurement_ids: list[str] | None = None,
) -> bytes:
    """Run one analysis and return a ZIP of every table, every trace and a README.

    The traces use the analysis's own linewidth seed, so each trace fit is the one
    that produced its row in `points.csv`.
    """
    analysis = analyze_dataset(
        directory,
        initial_perpendicular_field_t,
        geometry=geometry,
        initial_linewidth_pp_oe=initial_linewidth_pp_oe,
        excluded_measurement_ids=excluded_measurement_ids,
    )
    exported_utc = _timestamp()
    buffer = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for table in EXPORT_TABLES:
            archive.writestr(f"{table}.csv", analysis_table_csv(analysis, table, exported_utc))
        files = list_measurement_files(directory)
        for index, (measurement_id, _) in enumerate(files):
            name = safe_filename(measurement_id)
            if name in used:
                name = safe_filename(f"{name.removesuffix('.csv')}-{index}")
            used.add(name)
            trace = analyze_trace(directory, measurement_id, analysis["initial_linewidth_pp_oe"])
            archive.writestr(f"traces/{name}", trace_csv(trace, exported_utc))
        archive.writestr("README.txt", _readme(analysis, exported_utc, len(files)))
    return buffer.getvalue()

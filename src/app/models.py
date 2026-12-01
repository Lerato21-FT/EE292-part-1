"""Typed API request and response models."""

from typing import Literal

from pydantic import BaseModel, Field

Geometry = Literal["in_plane", "out_of_plane"]


class ParameterBound(BaseModel):
    """Widest range a Kittel parameter may take; a fitter can narrow it from the data."""

    name: str
    lower: float
    upper: float
    unit: str


class ModelScopeItem(BaseModel):
    """One stated assumption or limit of a geometry's model."""

    title: str
    text: str


class GeometryInfo(BaseModel):
    """Everything the page shows about one measurement geometry, from its backend record."""

    geometry: Geometry
    name: str = Field(description="Plain name, for example 'in-plane'.")
    heading: str
    model_label: str
    default_initial_perpendicular_field_t: float
    min_initial_perpendicular_field_t: float
    max_initial_perpendicular_field_t: float
    uses_linewidth_seed: bool = Field(description="The fit takes an initial ΔHpp from the user.")
    default_initial_linewidth_pp_oe: float | None
    parameter_bounds: list[ParameterBound]
    equation: str = Field(description="Plain-text Kittel equation; also the accessible label.")
    equation_mathml: str = Field(description="Fixed MathML for the same equation.")
    plot_equation_html: str = Field(description="Fixed Plotly-annotation markup.")
    fourfold_note: str
    model_scope: list[ModelScopeItem]


class MeasurementSummary(BaseModel):
    """Metadata for one field sweep."""

    measurement_id: str
    filename: str
    frequency_ghz: float


class ResonancePoint(BaseModel):
    """Resonance field and linewidth extracted from one sweep, with quality flags."""

    measurement_id: str
    filename: str
    frequency_ghz: float
    resonance_field_oe: float | None
    linewidth_pp_oe: float | None
    resonance_r_squared: float | None
    low_quality: bool = Field(description="Resonance R² is below the 0.98 inspection threshold.")
    modulation_rms_oe: float | None = Field(description="RMS modulation read from the filename.")
    modulation_pp_oe: float | None = Field(description="Peak-to-peak modulation, 2√2 × RMS.")
    modulation_warning: bool = Field(description="Peak-to-peak modulation exceeds ΔHpp/3.")
    extraction_error: str | None
    excluded: bool


class CurvePoint(BaseModel):
    """Coordinate pair for a server-generated fit curve."""

    field_oe: float | None = None
    frequency_ghz: float
    linewidth_pp_oe: float | None = None


class KittelFitResult(BaseModel):
    """Geometry-specific Kittel parameters, 1σ standard errors and model curve."""

    g_factor: float
    g_factor_sigma: float | None
    effective_perpendicular_field_t: float
    effective_perpendicular_field_sigma_t: float | None
    fourfold_field_t: float | None
    fourfold_field_sigma_t: float | None
    r_squared: float
    at_bound: list[str] = Field(description="Parameters that ended at a fit bound.")
    mirror_effective_perpendicular_field_t: float | None = Field(
        default=None,
        description="In-plane only: Beff,⊥ of the mirror solution that fits equally well.",
    )
    mirror_fourfold_field_t: float | None = Field(
        default=None, description="In-plane only: B4 of the mirror solution."
    )
    equation: str
    curve: list[CurvePoint]


class LinewidthFitResult(BaseModel):
    """Fitted linewidth slope, damping, 1σ standard errors and model curve."""

    slope_oe_per_ghz: float
    slope_sigma_oe_per_ghz: float
    intercept_oe: float
    intercept_sigma_oe: float
    damping: float
    damping_sigma: float
    damping_resolved: bool = Field(description="Slope exceeds two standard errors.")
    damping_established: bool = Field(
        description="No concern undermines α: resolved slope, R² ≥ 0.5, ΔH0 + 2σ ≥ 0."
    )
    damping_concerns: list[str] = Field(description="Why α is not established, if it is not.")
    r_squared: float
    equation: str
    curve: list[CurvePoint]


class AnalysisResponse(BaseModel):
    """Full extracted FMR dataset, fit results, and quality warnings."""

    geometry: Geometry
    geometry_info: GeometryInfo
    initial_perpendicular_field_t: float
    initial_linewidth_pp_oe: float | None
    measurements: list[ResonancePoint]
    included_measurement_count: int
    kittel_fit: KittelFitResult | None
    linewidth_fit: LinewidthFitResult | None
    fit_error: str | None = Field(description="Why no magnetic-property fit is available.")
    linewidth_fit_error: str | None = Field(
        description="Why the linewidth fit alone is unavailable while the Kittel fit succeeded."
    )
    warnings: list[str]
    summary: list[str] = Field(
        description="Two or three plain sentences stating the outcome, built from the fields above."
    )


class TraceResponse(BaseModel):
    """Measured lock-in trace and its fitted derivative-Lorentzian curve."""

    measurement_id: str
    filename: str
    frequency_ghz: float
    resonance_field_oe: float | None
    linewidth_pp_oe: float | None
    r_squared: float | None
    low_quality: bool
    extraction_error: str | None
    field_oe: list[float]
    signal: list[float]
    fit_signal: list[float]


class DatasetUploadResponse(BaseModel):
    """Result of accepting a replacement dataset."""

    measurement_count: int
    geometry: Geometry

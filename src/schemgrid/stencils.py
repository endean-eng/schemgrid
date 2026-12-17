"""Stencil registry, theme loader, bidirectional component geometry, and catalog renderer."""

from __future__ import annotations

import functools
import json
import math
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from schemgrid.errors import SchemgridError
from schemgrid.layout import FootprintFn, PortLookupFn
from schemgrid.schema import CELL_PX, TRACK_PX

SCALE_MIN: float = 0.40
SCALE_MAX: float = 3.00

_DATA_DIR: Path = Path(__file__).resolve().parent / "data"
_THEMES_DIR: Path = _DATA_DIR / "themes"
_STENCILS_DIR: Path = _DATA_DIR / "stencils"

_VALID_DIRS: frozenset[str] = frozenset(("N", "S", "E", "W"))
_CW_DIRS: tuple[str, ...] = ("N", "E", "S", "W")
_VALID_ROTS: frozenset[int] = frozenset((0, 90, 180, 270))
_VALID_PRIM_KINDS: frozenset[str] = frozenset(
    ("path", "rect", "circle", "ellipse", "line", "polyline", "polygon")
)
_FLARE_LEADOUT_KINDS: frozenset[str] = frozenset(("SAE45_M", "SAE45_SWIVEL", "HOSE_END"))

_SPACE_RE = re.compile(r"\s+")
_INCH_SUFFIX_RE = re.compile(
    r'(?:\s*(?:"|\'\')|(?:\s+|(?<=\d))(?:inch(?:es)?|in\.?))+$',
    re.IGNORECASE,
)
_REDUCER_SPLIT_RE = re.compile(r"\s*[xX\u00d7]\s*")


@dataclass(frozen=True)
class PortDef:
    """Declarative stencil port definition in centered local stencil coordinates."""

    name: str
    pos_px: tuple[float, float]
    dir: str
    mate_kind: str | None = None
    mate_size: str | None = None
    optional: bool = False


@dataclass(frozen=True)
class UprightGlyph:
    """Intrinsic upright text glyph anchored in local stencil coordinates."""

    text: str
    at_px: tuple[float, float] = (0.0, 0.0)
    font_size_px: float = 11.0


@dataclass(frozen=True)
class ResolvedUprightGlyph:
    """World-positioned text glyph kept unmirrored and unrotated across component transforms."""

    text: str
    world_px: tuple[float, float]
    font_size_px: float = 11.0
    mirrored: bool = False
    rot_deg: int = 0


@dataclass(frozen=True)
class ResolvedPort:
    """World-resolved component port with sub-grid lead-in stub and mating metadata."""

    name: str
    raw_px: tuple[float, float]
    stub_subgrid: tuple[int, int]
    stub_px: tuple[float, float]
    dir: str
    mate_kind: str | None = None
    mate_size: str | None = None
    optional: bool = False


@dataclass(frozen=True)
class StencilDef:
    """Immutable schematic symbol definition loaded from bundled packs, parametric builders, or SVG."""

    stencil_id: str
    display_name: str
    domain: str
    provenance: str
    size_cells: tuple[float, float]
    ports: dict[str, PortDef]
    primitives: tuple[dict[str, Any], ...]
    upright_glyphs: tuple[UprightGlyph, ...] = ()
    is_portal: bool = False
    slots: int = 1
    is_rail_flag: bool = False
    has_body_text: bool = False
    is_reducer: bool = False
    preserve_svg_styles: bool = False


@dataclass(frozen=True)
class ResolvedComponentGeometry:
    """Transformed world footprint, resolved ports, and upright glyphs for a placed component."""

    comp_id: str
    stencil: StencilDef
    center_px: tuple[float, float]
    footprint_cells: tuple[float, float]
    bbox_px: tuple[float, float, float, float]
    flip_x: bool
    flip_y: bool
    rot: int
    scale: float
    preserve_svg_styles: bool
    ports: dict[str, ResolvedPort]
    upright_glyphs: tuple[ResolvedUprightGlyph, ...]


@dataclass(frozen=True)
class LineStyleDef:
    """Named net routing stroke, arrow, pill, and opt-in corner filleting preset."""

    style_id: str
    domain: str
    stroke_width_px: float
    dasharray: str | None = None
    double_line: bool = False
    visible: bool = True
    show_arrows: bool = False
    show_pills: bool = True
    corner_radius_px: float = 0.0


@dataclass(frozen=True)
class ThemeDef:
    """Color palettes, monospace label metrics, and named line style definitions."""

    theme_id: str
    palettes: dict[str, dict[str, str]]
    font_family: str
    font_size_px: float
    sublabel_font_size_px: float
    char_advance_ratio: float
    line_height_ratio: float
    label_pad_px: float
    occlusion_safety_px: float
    line_styles: dict[str, LineStyleDef]


def _clean_zero(val: float) -> float:
    return 0.0 if val == 0.0 else float(val)


def _is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)


def _read_json_no_bom_with_text(
    path: Path,
    *,
    error_code: str,
    msg_prefix: str = "",
) -> tuple[dict[str, Any], str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SchemgridError(
            f"{msg_prefix}Failed to read {path}: {exc}",
            code=error_code,
            exit_code=2,
        ) from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SchemgridError(
            f"{msg_prefix}UTF-8 BOM is forbidden in {path}.",
            code=error_code,
            exit_code=2,
        )
    try:
        text = raw.decode("utf-8")
        data = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SchemgridError(
            f"{msg_prefix}Failed to parse JSON in {path}: {exc}",
            code=error_code,
            exit_code=2,
        ) from exc
    if not isinstance(data, dict):
        raise SchemgridError(
            f"{msg_prefix}Root JSON value in {path} must be an object.",
            code=error_code,
            exit_code=2,
        )
    return (data, text)


def read_json_no_bom(
    path: Path,
    *,
    error_code: str,
    msg_prefix: str = "",
) -> dict[str, Any]:
    """Read and parse a UTF-8 No-BOM JSON object from disk."""
    data, _ = _read_json_no_bom_with_text(path, error_code=error_code, msg_prefix=msg_prefix)
    return data


def normalize_mate_size(raw: str) -> str:
    """Normalize nominal fitting/pipe size strings by stripping inch suffixes and extra whitespace."""
    cleaned = _SPACE_RE.sub(" ", raw.strip())
    cleaned = _INCH_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip()


def load_provenance_policy(path: Path | None = None) -> dict[str, Any]:
    """Load the bundled PROVENANCE.json allowlist and banned-substring policy."""
    policy_path = path if path is not None else (_STENCILS_DIR / "PROVENANCE.json")
    data = read_json_no_bom(policy_path, error_code="PROVENANCE_VIOLATION")
    allowed = data.get("allowed_provenance")
    banned = data.get("banned_substrings")
    if not isinstance(allowed, list) or not all(isinstance(x, str) for x in allowed):
        raise SchemgridError(
            f"Invalid allowed_provenance in {policy_path}.",
            code="PROVENANCE_VIOLATION",
            exit_code=2,
        )
    if not isinstance(banned, list) or not all(isinstance(x, str) for x in banned):
        raise SchemgridError(
            f"Invalid banned_substrings in {policy_path}.",
            code="PROVENANCE_VIOLATION",
            exit_code=2,
        )
    return data


def validate_bundled_provenance(
    pack_data: dict[str, Any],
    *,
    policy: dict[str, Any] | None = None,
    source_name: str = "<bundled>",
    raw_text: str | None = None,
) -> None:
    """Enforce allowed provenance tags, non-scaling strokes, and zero banned substrings on bundled packs."""
    pol = policy if policy is not None else load_provenance_policy()
    allowed = frozenset(pol["allowed_provenance"])
    banned = [s.lower() for s in pol["banned_substrings"]]

    serialized = (
        raw_text.lower()
        if raw_text is not None
        else json.dumps(pack_data, ensure_ascii=False).lower()
    )
    for bad in banned:
        if bad in serialized:
            raise SchemgridError(
                f"Banned provenance substring '{bad}' found in {source_name}.",
                code="PROVENANCE_VIOLATION",
                exit_code=2,
            )

    root_prov = pack_data.get("provenance")
    if root_prov is not None and root_prov not in allowed:
        raise SchemgridError(
            f"Disallowed pack provenance '{root_prov}' in {source_name}.",
            code="PROVENANCE_VIOLATION",
            exit_code=2,
        )

    stencils_map = pack_data.get("stencils")
    if not isinstance(stencils_map, dict):
        raise SchemgridError(
            f"Missing 'stencils' object in {source_name}.",
            code="PROVENANCE_VIOLATION",
            exit_code=2,
        )

    for sid, rec in stencils_map.items():
        if not isinstance(rec, dict):
            raise SchemgridError(
                f"Stencil '{sid}' in {source_name} must be an object.",
                code="PROVENANCE_VIOLATION",
                exit_code=2,
            )
        prov = rec.get("provenance")
        if prov not in allowed:
            raise SchemgridError(
                f"Stencil '{sid}' in {source_name} has disallowed provenance '{prov}'.",
                code="PROVENANCE_VIOLATION",
                exit_code=2,
            )
        primitives = rec.get("primitives")
        if not isinstance(primitives, list):
            raise SchemgridError(
                f"Stencil '{sid}' in {source_name} must declare a primitives list.",
                code="PROVENANCE_VIOLATION",
                exit_code=2,
            )
        for idx, prim in enumerate(primitives):
            if not isinstance(prim, dict) or prim.get("non_scaling_stroke") is not True:
                raise SchemgridError(
                    f"Stencil '{sid}' primitive {idx} in {source_name} must set non_scaling_stroke=true.",
                    code="PROVENANCE_VIOLATION",
                    exit_code=2,
                )


def parse_upright_glyphs(
    raw_glyphs: Any,
    *,
    error_code: str,
    source_name: str,
    coord_fn: Callable[[float], float] = _clean_zero,
    msg_prefix: str = "",
) -> tuple[UprightGlyph, ...]:
    """Validate and parse upright_glyphs records from stencil JSON or SVG sidecars."""
    if not isinstance(raw_glyphs, list):
        raise SchemgridError(
            f"{msg_prefix}{source_name} has invalid upright_glyphs.",
            code=error_code,
            exit_code=2,
        )
    upright_glyphs: list[UprightGlyph] = []
    for gcfg in raw_glyphs:
        if not isinstance(gcfg, dict) or not isinstance(gcfg.get("text"), str):
            raise SchemgridError(
                f"{msg_prefix}{source_name} has invalid upright glyph.",
                code=error_code,
                exit_code=2,
            )
        at_raw = gcfg.get("at", [0.0, 0.0])
        if (
            not isinstance(at_raw, (list, tuple))
            or len(at_raw) != 2
            or not _is_finite_num(at_raw[0])
            or not _is_finite_num(at_raw[1])
        ):
            raise SchemgridError(
                f"{msg_prefix}{source_name} has invalid glyph anchor {at_raw!r}.",
                code=error_code,
                exit_code=2,
            )
        fs_raw = gcfg.get("font_size_px", 11.0)
        if not _is_finite_num(fs_raw) or float(fs_raw) <= 0.0:
            raise SchemgridError(
                f"{msg_prefix}{source_name} has invalid glyph font_size_px.",
                code=error_code,
                exit_code=2,
            )
        upright_glyphs.append(
            UprightGlyph(
                text=gcfg["text"],
                at_px=(coord_fn(float(at_raw[0])), coord_fn(float(at_raw[1]))),
                font_size_px=float(fs_raw),
            )
        )
    return tuple(upright_glyphs)


def _parse_stencil_record(
    stencil_id: str,
    rec: dict[str, Any],
    *,
    default_domain: str,
    provenance_override: str | None = None,
    source_name: str = "<stencil>",
) -> StencilDef:
    display_name = str(rec.get("display_name") or stencil_id)
    domain = str(rec.get("domain") or default_domain)
    provenance = provenance_override if provenance_override is not None else str(rec.get("provenance") or "private")

    raw_size = rec.get("size_cells", [1.0, 1.0])
    if (
        not isinstance(raw_size, (list, tuple))
        or len(raw_size) != 2
        or not _is_finite_num(raw_size[0])
        or not _is_finite_num(raw_size[1])
        or float(raw_size[0]) <= 0.0
        or float(raw_size[1]) <= 0.0
    ):
        raise SchemgridError(
            f"Stencil '{stencil_id}' in {source_name} has invalid size_cells {raw_size!r}.",
            code="STENCIL_SCHEMA_ERROR",
            exit_code=2,
        )
    size_cells = (float(raw_size[0]), float(raw_size[1]))

    raw_ports = rec.get("ports", {})
    if not isinstance(raw_ports, dict):
        raise SchemgridError(
            f"Stencil '{stencil_id}' in {source_name} has invalid ports map.",
            code="STENCIL_SCHEMA_ERROR",
            exit_code=2,
        )
    ports: dict[str, PortDef] = {}
    for pname, pcfg in raw_ports.items():
        if not isinstance(pname, str) or not pname.strip() or not isinstance(pcfg, dict):
            raise SchemgridError(
                f"Stencil '{stencil_id}' in {source_name} has invalid port '{pname}'.",
                code="STENCIL_SCHEMA_ERROR",
                exit_code=2,
            )
        pos_raw = pcfg.get("pos")
        if (
            not isinstance(pos_raw, (list, tuple))
            or len(pos_raw) != 2
            or not _is_finite_num(pos_raw[0])
            or not _is_finite_num(pos_raw[1])
        ):
            raise SchemgridError(
                f"Port '{pname}' on stencil '{stencil_id}' has invalid pos {pos_raw!r}.",
                code="STENCIL_SCHEMA_ERROR",
                exit_code=2,
            )
        pdir = pcfg.get("dir")
        if pdir not in _VALID_DIRS:
            raise SchemgridError(
                f"Port '{pname}' on stencil '{stencil_id}' has invalid dir {pdir!r}.",
                code="STENCIL_SCHEMA_ERROR",
                exit_code=2,
            )
        mk = pcfg.get("mate_kind")
        ms_raw = pcfg.get("mate_size")
        ms = normalize_mate_size(ms_raw) if isinstance(ms_raw, str) and ms_raw.strip() else None
        ports[pname] = PortDef(
            name=pname,
            pos_px=(_clean_zero(float(pos_raw[0])), _clean_zero(float(pos_raw[1]))),
            dir=pdir,
            mate_kind=mk if isinstance(mk, str) and mk.strip() else None,
            mate_size=ms,
            optional=bool(pcfg.get("optional", False)),
        )

    raw_prims = rec.get("primitives", [])
    if not isinstance(raw_prims, list):
        raise SchemgridError(
            f"Stencil '{stencil_id}' in {source_name} has invalid primitives list.",
            code="STENCIL_SCHEMA_ERROR",
            exit_code=2,
        )
    primitives: list[dict[str, Any]] = []
    for prim in raw_prims:
        if not isinstance(prim, dict) or prim.get("kind") not in _VALID_PRIM_KINDS:
            raise SchemgridError(
                f"Stencil '{stencil_id}' in {source_name} has invalid primitive {prim!r}.",
                code="STENCIL_SCHEMA_ERROR",
                exit_code=2,
            )
        primitives.append(dict(prim))

    upright_glyphs = parse_upright_glyphs(
        rec.get("upright_glyphs", []),
        error_code="STENCIL_SCHEMA_ERROR",
        source_name=f"Stencil '{stencil_id}' in {source_name}",
    )

    is_portal = bool(rec.get("is_portal", False))
    slots_raw = rec.get("slots", 4 if is_portal else 1)
    if isinstance(slots_raw, bool) or not isinstance(slots_raw, int) or slots_raw < 1:
        raise SchemgridError(
            f"Stencil '{stencil_id}' in {source_name} has invalid slots {slots_raw!r}.",
            code="STENCIL_SCHEMA_ERROR",
            exit_code=2,
        )

    return StencilDef(
        stencil_id=stencil_id,
        display_name=display_name,
        domain=domain,
        provenance=provenance,
        size_cells=size_cells,
        ports=ports,
        primitives=tuple(primitives),
        upright_glyphs=upright_glyphs,
        is_portal=is_portal,
        slots=slots_raw,
        is_rail_flag=bool(rec.get("is_rail_flag", False)),
        has_body_text=bool(rec.get("has_body_text", False)),
        is_reducer=bool(rec.get("is_reducer", False)),
        preserve_svg_styles=bool(rec.get("preserve_svg_styles", False)),
    )


def load_theme(theme_path: Path | str | None = None) -> ThemeDef:
    """Load the bundled default theme and optionally merge a custom JSON theme override."""
    base = read_json_no_bom(_THEMES_DIR / "default.json", error_code="THEME_LOAD_ERROR")

    theme_id = str(base["theme_id"])
    palettes: dict[str, dict[str, str]] = {
        k: {pk: str(pv) for pk, pv in v.items()} for k, v in base["palettes"].items()
    }
    metrics: dict[str, Any] = dict(base["metrics"])
    line_styles_raw: dict[str, dict[str, Any]] = {
        k: dict(v) for k, v in base["line_styles"].items()
    }

    if theme_path is not None:
        override = read_json_no_bom(Path(theme_path), error_code="THEME_LOAD_ERROR")
        if "theme_id" in override:
            if not isinstance(override["theme_id"], str) or not override["theme_id"].strip():
                raise SchemgridError(
                    "Theme override 'theme_id' must be a non-empty string.",
                    code="THEME_LOAD_ERROR",
                    exit_code=2,
                )
            theme_id = override["theme_id"]

        if "palettes" in override:
            ov_palettes = override["palettes"]
            if not isinstance(ov_palettes, dict):
                raise SchemgridError(
                    "Theme override 'palettes' must be an object.",
                    code="THEME_LOAD_ERROR",
                    exit_code=2,
                )
            for pname, pdict in ov_palettes.items():
                if not isinstance(pdict, dict):
                    raise SchemgridError(
                        f"Theme override palette '{pname}' must be an object.",
                        code="THEME_LOAD_ERROR",
                        exit_code=2,
                    )
                merged_p = dict(palettes.get(pname, {}))
                for ck, cv in pdict.items():
                    merged_p[str(ck)] = str(cv)
                palettes[str(pname)] = merged_p

        if "metrics" in override:
            ov_metrics = override["metrics"]
            if not isinstance(ov_metrics, dict):
                raise SchemgridError(
                    "Theme override 'metrics' must be an object.",
                    code="THEME_LOAD_ERROR",
                    exit_code=2,
                )
            metrics.update(ov_metrics)

        if "line_styles" in override:
            ov_styles = override["line_styles"]
            if not isinstance(ov_styles, dict):
                raise SchemgridError(
                    "Theme override 'line_styles' must be an object.",
                    code="THEME_LOAD_ERROR",
                    exit_code=2,
                )
            for sid, scfg in ov_styles.items():
                if not isinstance(scfg, dict):
                    raise SchemgridError(
                        f"Theme override line style '{sid}' must be an object.",
                        code="THEME_LOAD_ERROR",
                        exit_code=2,
                    )
                merged_s = dict(
                    line_styles_raw.get(
                        sid,
                        {
                            "domain": "custom",
                            "stroke_width_px": 2.0,
                            "dasharray": None,
                            "double_line": False,
                            "visible": True,
                            "show_arrows": False,
                            "show_pills": True,
                            "corner_radius_px": 0.0,
                        },
                    )
                )
                merged_s.update(scfg)
                line_styles_raw[str(sid)] = merged_s

    num_metric_keys = (
        "font_size_px",
        "sublabel_font_size_px",
        "char_advance_ratio",
        "line_height_ratio",
        "label_pad_px",
        "occlusion_safety_px",
    )
    for mk in num_metric_keys:
        if not _is_finite_num(metrics.get(mk)):
            raise SchemgridError(
                f"Theme metric '{mk}' must be a finite number.",
                code="THEME_LOAD_ERROR",
                exit_code=2,
            )

    line_styles: dict[str, LineStyleDef] = {}
    for sid, scfg in line_styles_raw.items():
        sw = scfg.get("stroke_width_px")
        cr = scfg.get("corner_radius_px", 0.0)
        if not _is_finite_num(sw) or float(sw) < 0.0 or not _is_finite_num(cr) or float(cr) < 0.0:
            raise SchemgridError(
                f"Theme line style '{sid}' has invalid numeric stroke_width_px or corner_radius_px.",
                code="THEME_LOAD_ERROR",
                exit_code=2,
            )
        da = scfg.get("dasharray")
        if da is not None and not isinstance(da, str):
            raise SchemgridError(
                f"Theme line style '{sid}' dasharray must be a string or null.",
                code="THEME_LOAD_ERROR",
                exit_code=2,
            )
        line_styles[sid] = LineStyleDef(
            style_id=sid,
            domain=str(scfg.get("domain", "custom")),
            stroke_width_px=float(sw),
            dasharray=da,
            double_line=bool(scfg.get("double_line", False)),
            visible=bool(scfg.get("visible", True)),
            show_arrows=bool(scfg.get("show_arrows", False)),
            show_pills=bool(scfg.get("show_pills", True)),
            corner_radius_px=float(cr),
        )

    return ThemeDef(
        theme_id=theme_id,
        palettes=palettes,
        font_family=str(metrics["font_family"]),
        font_size_px=float(metrics["font_size_px"]),
        sublabel_font_size_px=float(metrics["sublabel_font_size_px"]),
        char_advance_ratio=float(metrics["char_advance_ratio"]),
        line_height_ratio=float(metrics["line_height_ratio"]),
        label_pad_px=float(metrics["label_pad_px"]),
        occlusion_safety_px=float(metrics["occlusion_safety_px"]),
        line_styles=line_styles,
    )


def _validate_transform(comp: dict[str, Any], comp_id: str = "<component>") -> tuple[bool, bool, int, float]:
    flip_x = comp.get("flip_x", False)
    if not isinstance(flip_x, bool):
        raise SchemgridError(
            f"Component '{comp_id}' flip_x must be a boolean, got {flip_x!r}.",
            code="INVALID_TRANSFORM",
            exit_code=2,
        )
    flip_y = comp.get("flip_y", False)
    if not isinstance(flip_y, bool):
        raise SchemgridError(
            f"Component '{comp_id}' flip_y must be a boolean, got {flip_y!r}.",
            code="INVALID_TRANSFORM",
            exit_code=2,
        )
    rot = comp.get("rot", 0)
    if isinstance(rot, bool) or not isinstance(rot, int) or rot not in _VALID_ROTS:
        raise SchemgridError(
            f"Component '{comp_id}' rot must be one of 0, 90, 180, 270; got {rot!r}.",
            code="INVALID_TRANSFORM",
            exit_code=2,
        )
    scale_raw = comp.get("scale", 1.0)
    if not _is_finite_num(scale_raw):
        raise SchemgridError(
            f"Component '{comp_id}' scale must be a finite number in [{SCALE_MIN}, {SCALE_MAX}]; got {scale_raw!r}.",
            code="INVALID_TRANSFORM",
            exit_code=2,
        )
    scale = float(scale_raw)
    if scale < SCALE_MIN or scale > SCALE_MAX:
        raise SchemgridError(
            f"Component '{comp_id}' scale {scale} outside [{SCALE_MIN}, {SCALE_MAX}].",
            code="INVALID_TRANSFORM",
            exit_code=2,
        )
    return (flip_x, flip_y, rot, scale)


def _transform_point(px: float, py: float, flip_x: bool, flip_y: bool, rot: int) -> tuple[float, float]:
    x1 = -px if flip_x else px
    y1 = -py if flip_y else py
    if rot == 0:
        x2, y2 = x1, y1
    elif rot == 90:
        x2, y2 = -y1, x1
    elif rot == 180:
        x2, y2 = -x1, -y1
    else:
        x2, y2 = y1, -x1
    return (_clean_zero(x2), _clean_zero(y2))


def _transform_dir(direction: str, flip_x: bool, flip_y: bool, rot: int) -> str:
    d1 = direction
    if flip_x:
        if d1 == "E":
            d1 = "W"
        elif d1 == "W":
            d1 = "E"
    if flip_y:
        if d1 == "N":
            d1 = "S"
        elif d1 == "S":
            d1 = "N"
    return _CW_DIRS[(_CW_DIRS.index(d1) + (rot // 90)) % 4]


@functools.lru_cache(maxsize=1)
def _load_bundled_packs() -> tuple[dict[str, Any], dict[str, StencilDef]]:
    # Cache immutable bundled packs across registry instantiations to avoid repeated disk I/O and provenance re-serialization.
    policy = load_provenance_policy()
    bundled: dict[str, StencilDef] = {}
    for pack_path in sorted(_STENCILS_DIR.glob("*.json"), key=lambda p: p.name):
        if pack_path.name == "PROVENANCE.json" or pack_path.name.endswith(".ports.json"):
            continue
        pack_data, pack_text = _read_json_no_bom_with_text(
            pack_path,
            error_code="STENCIL_SCHEMA_ERROR",
        )
        validate_bundled_provenance(
            pack_data,
            policy=policy,
            source_name=pack_path.name,
            raw_text=pack_text,
        )
        default_domain = str(pack_data.get("domain") or pack_path.stem)
        for sid, rec in pack_data["stencils"].items():
            bundled[sid] = _parse_stencil_record(
                sid,
                rec,
                default_domain=default_domain,
                source_name=pack_path.name,
            )
    return (policy, bundled)


class StencilRegistry:
    """Precedence-ordered stencil resolver across CLI, spec, env, parametric, and bundled sources."""

    def __init__(
        self,
        *,
        cli_stencil_dirs: Sequence[Path | str] = (),
        spec_stencil_dirs: Sequence[Path | str] = (),
        spec_dir: Path | None = None,
        env_stencil_dir: str | None = None,
    ) -> None:
        ordered_dirs: list[Path] = []
        for raw_dir in cli_stencil_dirs:
            p = Path(raw_dir)
            if not p.is_dir():
                raise SchemgridError(
                    f"CLI stencil directory does not exist: {p}",
                    code="STENCIL_DIR_NOT_FOUND",
                    exit_code=2,
                )
            ordered_dirs.append(p)

        policy, bundled = _load_bundled_packs()
        self._policy: dict[str, Any] = dict(policy)
        self._private_tag: str = str(self._policy.get("external_private_tag", "private"))
        self._external: dict[str, StencilDef] = {}
        self._bundled: dict[str, StencilDef] = dict(bundled)

        base_spec_dir = Path(spec_dir) if spec_dir is not None else Path.cwd()
        for raw_dir in spec_stencil_dirs:
            p = Path(raw_dir)
            if not p.is_absolute():
                p = base_spec_dir / p
            if p.is_dir():
                ordered_dirs.append(p)

        raw_env = os.environ.get("SCHEMGRID_STENCIL_DIR", "") if env_stencil_dir is None else env_stencil_dir
        if raw_env:
            for token in raw_env.split(os.pathsep):
                stripped = token.strip()
                if stripped:
                    p = Path(stripped)
                    if p.is_dir():
                        ordered_dirs.append(p)

        for ext_dir in ordered_dirs:
            self._scan_external_dir(ext_dir)

    def _scan_external_dir(self, directory: Path) -> None:
        from schemgrid.svg_ingest import ingest_custom_svg

        for svg_path in sorted(directory.glob("*.svg"), key=lambda p: p.name):
            stencil = ingest_custom_svg(svg_path)
            if stencil.stencil_id not in self._external:
                self._external[stencil.stencil_id] = stencil

        for json_path in sorted(directory.glob("*.json"), key=lambda p: p.name):
            # Why not glob("*.json") unfiltered: <id>.ports.json sidecars and PROVENANCE.json are metadata, not standalone stencil packs.
            if json_path.name.endswith(".ports.json") or json_path.name == "PROVENANCE.json":
                continue
            data = read_json_no_bom(json_path, error_code="STENCIL_SCHEMA_ERROR")
            if isinstance(data.get("stencils"), dict):
                default_domain = str(data.get("domain") or "custom")
                for sid in sorted(data["stencils"].keys()):
                    rec = data["stencils"][sid]
                    if not isinstance(rec, dict):
                        continue
                    if sid not in self._external:
                        self._external[sid] = _parse_stencil_record(
                            sid,
                            rec,
                            default_domain=default_domain,
                            provenance_override=self._private_tag,
                            source_name=str(json_path),
                        )
            else:
                sid = str(data.get("stencil_id") or json_path.stem)
                if sid not in self._external:
                    self._external[sid] = _parse_stencil_record(
                        sid,
                        data,
                        default_domain=str(data.get("domain") or "custom"),
                        provenance_override=self._private_tag,
                        source_name=str(json_path),
                    )

    def resolve(self, stencil_id: str, comp: dict[str, Any] | None = None) -> StencilDef:
        """Resolve stencil_id across external custom, parametric, and bundled stencil layers."""
        if stencil_id in self._external:
            return self._external[stencil_id]
        from schemgrid.parametric import build_parametric_stencil, is_parametric_stencil

        if is_parametric_stencil(stencil_id):
            return build_parametric_stencil(stencil_id, comp or {})
        if stencil_id in self._bundled:
            return self._bundled[stencil_id]
        raise SchemgridError(
            f"Unknown stencil '{stencil_id}'.",
            code="UNKNOWN_STENCIL",
            exit_code=2,
        )

    def list_stencils(self, *, domain: str | None = None) -> list[StencilDef]:
        """Return all registered static and external stencils sorted by domain and stencil_id."""
        merged = dict(self._bundled)
        merged.update(self._external)
        items = list(merged.values())
        if domain is not None:
            items = [s for s in items if s.domain == domain]
        items.sort(key=lambda s: (s.domain, s.stencil_id))
        return items

    def make_footprint_fn(self) -> FootprintFn:
        """Return a layout-compatible callback computing rotated and scaled cell footprints."""
        def _footprint(cid: str, comp: dict[str, Any]) -> tuple[float, float]:
            sid = comp.get("stencil")
            if not isinstance(sid, str) or not sid.strip():
                return (1.0, 1.0)
            stencil = self.resolve(sid, comp)
            _, _, rot, scale = _validate_transform(comp, cid)
            w0, h0 = stencil.size_cells
            if rot in (90, 270):
                w0, h0 = h0, w0
            return (w0 * scale, h0 * scale)

        return _footprint

    def make_port_lookup_fn(self, components: dict[str, dict[str, Any]]) -> PortLookupFn:
        """Return a layout-compatible callback resolving transformed port names by cardinal exit."""
        def _lookup(comp_id: str, cardinal_dir: str) -> str | None:
            comp = components.get(comp_id)
            if not isinstance(comp, dict):
                return None
            sid = comp.get("stencil")
            if not isinstance(sid, str) or not sid.strip():
                return None
            stencil = self.resolve(sid, comp)
            flip_x, flip_y, rot, _ = _validate_transform(comp, comp_id)
            required_matches: list[str] = []
            optional_matches: list[str] = []
            for pdef in stencil.ports.values():
                if _transform_dir(pdef.dir, flip_x, flip_y, rot) == cardinal_dir:
                    if pdef.optional:
                        optional_matches.append(pdef.name)
                    else:
                        required_matches.append(pdef.name)
            if required_matches:
                return required_matches[0]
            if optional_matches:
                return optional_matches[0]
            return None

        return _lookup


def resolve_component_geometry(
    comp_id: str,
    comp: dict[str, Any],
    global_pos: tuple[float, float],
    registry: StencilRegistry,
) -> ResolvedComponentGeometry:
    """Resolve world footprint, port stubs, upright glyphs, and mate sizes for a component.

    Applies local (flip_x, flip_y) reflection first, clockwise screen rotation
    second, and uniform scale third; upright glyphs transform only their anchor
    coordinates so text remains unmirrored and unrotated.
    """
    flip_x, flip_y, rot, scale = _validate_transform(comp, comp_id)
    sid = comp.get("stencil")
    if not isinstance(sid, str) or not sid.strip():
        raise SchemgridError(
            f"Component '{comp_id}' is missing a valid 'stencil' identifier.",
            code="UNKNOWN_STENCIL",
            exit_code=2,
        )
    stencil = registry.resolve(sid, comp)

    cx = _clean_zero(float(CELL_PX) * float(global_pos[0]))
    cy = _clean_zero(float(CELL_PX) * float(global_pos[1]))
    w0, h0 = stencil.size_cells
    w_rot, h_rot = (h0, w0) if rot in (90, 270) else (w0, h0)
    footprint_cells = (w_rot * scale, h_rot * scale)
    half_w = 0.5 * float(CELL_PX) * footprint_cells[0]
    half_h = 0.5 * float(CELL_PX) * footprint_cells[1]
    xmin = _clean_zero(cx - half_w)
    ymin = _clean_zero(cy - half_h)
    xmax = _clean_zero(cx + half_w)
    ymax = _clean_zero(cy + half_h)
    bbox_px = (xmin, ymin, xmax, ymax)

    raw_port_sizes = comp.get("port_sizes")
    port_sizes = raw_port_sizes if isinstance(raw_port_sizes, dict) else {}
    raw_comp_size = comp.get("size")
    comp_size = raw_comp_size.strip() if isinstance(raw_comp_size, str) and raw_comp_size.strip() else None

    major_size: str | None = None
    minor_size: str | None = None
    is_reducing_split = False
    if comp_size is not None:
        split_parts = _REDUCER_SPLIT_RE.split(comp_size)
        if len(split_parts) == 2 and split_parts[0].strip() and split_parts[1].strip():
            has_pair_ports = any(k in stencil.ports for k in ("inlet", "west")) and any(
                k in stencil.ports for k in ("outlet", "east")
            )
            if stencil.is_reducer or has_pair_ports:
                major_size = normalize_mate_size(split_parts[0])
                minor_size = normalize_mate_size(split_parts[1])
                is_reducing_split = True

    track = float(TRACK_PX)
    resolved_ports: dict[str, ResolvedPort] = {}
    for pname, pdef in stencil.ports.items():
        x2, y2 = _transform_point(pdef.pos_px[0], pdef.pos_px[1], flip_x, flip_y, rot)
        raw_x = _clean_zero(cx + scale * x2)
        raw_y = _clean_zero(cy + scale * y2)
        pdir = _transform_dir(pdef.dir, flip_x, flip_y, rot)
        # Why not unscaled 20 px: scale < 1.0 fittings must preserve miniaturized sub-grid stubs (e.g. scale=0.5 -> 10 px).
        lead_px = (
            max(track, 2.0 * track * min(scale, 1.0))
            if pdef.mate_kind in _FLARE_LEADOUT_KINDS
            else track
        )

        if pdir == "E":
            ux = math.ceil((max(xmax, raw_x) + lead_px - 1e-9) / track)
            uy = int(round(raw_y / track))
        elif pdir == "W":
            ux = math.floor((min(xmin, raw_x) - lead_px + 1e-9) / track)
            uy = int(round(raw_y / track))
        elif pdir == "S":
            ux = int(round(raw_x / track))
            uy = math.ceil((max(ymax, raw_y) + lead_px - 1e-9) / track)
        else:
            ux = int(round(raw_x / track))
            uy = math.floor((min(ymin, raw_y) - lead_px + 1e-9) / track)

        stub_px = (_clean_zero(ux * track), _clean_zero(uy * track))

        override_size = port_sizes.get(pname)
        if isinstance(override_size, str) and override_size.strip():
            mate_size: str | None = normalize_mate_size(override_size)
        elif comp_size is not None and pdef.mate_kind != "ELEC_PIN":
            if is_reducing_split:
                if pname in ("inlet", "west"):
                    mate_size = major_size
                elif pname in ("outlet", "east"):
                    mate_size = minor_size
                else:
                    mate_size = normalize_mate_size(pdef.mate_size) if pdef.mate_size else None
            else:
                mate_size = normalize_mate_size(comp_size)
        else:
            mate_size = normalize_mate_size(pdef.mate_size) if pdef.mate_size else None

        resolved_ports[pname] = ResolvedPort(
            name=pname,
            raw_px=(raw_x, raw_y),
            stub_subgrid=(ux, uy),
            stub_px=stub_px,
            dir=pdir,
            mate_kind=pdef.mate_kind,
            mate_size=mate_size,
            optional=pdef.optional,
        )

    glyph_inputs = list(stencil.upright_glyphs)
    raw_body_text = comp.get("body_text")
    if isinstance(raw_body_text, str) and raw_body_text.strip():
        glyph_inputs.append(UprightGlyph(text=raw_body_text.strip(), at_px=(0.0, 0.0), font_size_px=11.0))

    resolved_glyphs: list[ResolvedUprightGlyph] = []
    for glyph in glyph_inputs:
        gx2, gy2 = _transform_point(glyph.at_px[0], glyph.at_px[1], flip_x, flip_y, rot)
        resolved_glyphs.append(
            ResolvedUprightGlyph(
                text=glyph.text,
                world_px=(_clean_zero(cx + scale * gx2), _clean_zero(cy + scale * gy2)),
                font_size_px=glyph.font_size_px,
                mirrored=False,
                rot_deg=0,
            )
        )

    comp_preserve = comp.get("preserve_svg_styles")
    preserve_svg_styles = comp_preserve if isinstance(comp_preserve, bool) else stencil.preserve_svg_styles

    return ResolvedComponentGeometry(
        comp_id=comp_id,
        stencil=stencil,
        center_px=(cx, cy),
        footprint_cells=footprint_cells,
        bbox_px=bbox_px,
        flip_x=flip_x,
        flip_y=flip_y,
        rot=rot,
        scale=scale,
        preserve_svg_styles=preserve_svg_styles,
        ports=resolved_ports,
        upright_glyphs=tuple(resolved_glyphs),
    )


def _serialize_stencil(s: StencilDef) -> dict[str, Any]:
    return {
        "stencil_id": s.stencil_id,
        "display_name": s.display_name,
        "domain": s.domain,
        "provenance": s.provenance,
        "size_cells": [s.size_cells[0], s.size_cells[1]],
        "flags": {
            "is_portal": s.is_portal,
            "slots": s.slots,
            "is_rail_flag": s.is_rail_flag,
            "has_body_text": s.has_body_text,
            "is_reducer": s.is_reducer,
        },
        "ports": [
            {
                "name": p.name,
                "dir": p.dir,
                "mate_kind": p.mate_kind,
                "optional": p.optional,
            }
            for p in s.ports.values()
        ],
    }


def _format_stencil_ports_and_flags(s: StencilDef) -> tuple[str, str]:
    port_tokens = [
        f"{p.name}:{p.dir}"
        + (f"/{p.mate_kind}" if p.mate_kind else "")
        + ("?" if p.optional else "")
        for p in s.ports.values()
    ]
    flag_tokens: list[str] = []
    if s.is_portal:
        flag_tokens.append(f"portal(slots={s.slots})")
    if s.is_rail_flag:
        flag_tokens.append("rail")
    if s.has_body_text:
        flag_tokens.append("body_text")
    if s.is_reducer:
        flag_tokens.append("reducer")
    flags_str = f" flags=[{','.join(flag_tokens)}]" if flag_tokens else ""
    return (", ".join(port_tokens), flags_str)


def _serialize_line_style(ls: LineStyleDef) -> dict[str, Any]:
    return {
        "style_id": ls.style_id,
        "domain": ls.domain,
        "stroke_width_px": ls.stroke_width_px,
        "dasharray": ls.dasharray,
        "double_line": ls.double_line,
        "visible": ls.visible,
        "corner_radius_px": ls.corner_radius_px,
    }


def _format_line_style_lines(styles_list: list[LineStyleDef]) -> list[str]:
    lines: list[str] = ["LINE_STYLES"]
    for ls in styles_list:
        dash_str = ls.dasharray if ls.dasharray else "solid"
        dbl_str = " double" if ls.double_line else ""
        vis_str = " hidden" if not ls.visible else ""
        lines.append(
            f"  {ls.style_id} ({ls.domain}) w={ls.stroke_width_px:g} {dash_str}"
            f"{dbl_str}{vis_str} r={ls.corner_radius_px:g}"
        )
    return lines


def render_catalog(
    registry: StencilRegistry | None = None,
    theme: ThemeDef | None = None,
    *,
    domain: str | None = None,
    as_json: bool = False,
    stencil_id: str | None = None,
    styles_only: bool = False,
) -> str:
    """Render a deterministic token-compact text or JSON catalog of stencils, parametric kinds, and line styles."""
    if stencil_id is not None:
        reg = registry if registry is not None else StencilRegistry()
        sdef = reg.resolve(stencil_id)
        if as_json:
            return json.dumps({"stencils": [_serialize_stencil(sdef)]}, indent=2)
        ports_str, flags_str = _format_stencil_ports_and_flags(sdef)
        return (
            f"STENCIL {sdef.stencil_id} ({sdef.display_name})\n"
            f"  domain={sdef.domain} provenance={sdef.provenance} "
            f"size={sdef.size_cells[0]:g}x{sdef.size_cells[1]:g}\n"
            f"  ports=[{ports_str}]{flags_str}"
        )

    thm = theme if theme is not None else load_theme()
    styles_list = [
        ls
        for ls in sorted(thm.line_styles.values(), key=lambda x: (x.domain, x.style_id))
        if domain is None or ls.domain == domain
    ]

    if styles_only:
        if as_json:
            return json.dumps(
                {"line_styles": [_serialize_line_style(ls) for ls in styles_list]},
                indent=2,
            )
        return "\n".join(_format_line_style_lines(styles_list))

    from schemgrid.parametric import PARAMETRIC_DOMAINS, PARAMETRIC_KINDS

    reg = registry if registry is not None else StencilRegistry()
    stencils = reg.list_stencils(domain=domain)
    parametric_list = [
        {
            "stencil_id": kind,
            "domain": PARAMETRIC_DOMAINS[kind],
            "pins": "1..48",
            "sides": ["single", "dual"],
        }
        for kind in sorted(PARAMETRIC_KINDS)
        if domain is None or PARAMETRIC_DOMAINS[kind] == domain
    ]

    if as_json:
        payload = {
            "stencils": [_serialize_stencil(s) for s in stencils],
            "parametric_families": parametric_list,
            "line_styles": [_serialize_line_style(ls) for ls in styles_list],
        }
        return json.dumps(payload, indent=2)

    lines: list[str] = ["STENCILS"]
    current_domain: str | None = None
    for s in stencils:
        if s.domain != current_domain:
            current_domain = s.domain
            lines.append(f"[{current_domain}]")
        ports_str, flags_str = _format_stencil_ports_and_flags(s)
        lines.append(
            f"  {s.stencil_id} size={s.size_cells[0]:g}x{s.size_cells[1]:g} "
            f"ports=[{ports_str}]{flags_str}"
        )

    if parametric_list:
        lines.append("PARAMETRIC (pins=1..48, sides=single|dual)")
        for pf in parametric_list:
            lines.append(f"  {pf['stencil_id']} domain={pf['domain']}")

    if styles_list:
        lines.extend(_format_line_style_lines(styles_list))

    return "\n".join(lines)

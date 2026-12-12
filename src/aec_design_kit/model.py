"""Public interchange. All geometry is in one registered coordinate system, in millimetres."""

from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PositiveInt,
    model_validator,
)
from shapely import Polygon

Key = Annotated[str, Field(min_length=1, max_length=160)]
XYZ = tuple[float, float, float]
XY = tuple[float, float]
Box = tuple[float, float, float, float, float, float]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Part(Strict):
    name: Key
    manufacturer: str = ""
    sku: str = ""
    unit: Key = "шт."
    qty: PositiveFloat = 1
    supply: Literal["purchase", "in_kit", "existing", "other"] = "purchase"
    identity: str = Field(
        default="",
        description="Unique role in the assembly, e.g. frame-1. Repeated roles are an error.",
    )
    evidence: str = ""


class Assembly(Strict):
    title: Key
    discipline: Key
    block_id: str = ""
    attributes: dict[str, str] = {}
    evidence: Key
    installation: str = ""
    parts: list[Part] = Field(min_length=1)
    dimensions_mm: tuple[PositiveFloat, PositiveFloat, PositiveFloat] | None = None


class Version(Strict):
    name: Key
    revision: PositiveInt


class Room(Strict):
    id: Key
    name: Key
    number: Key
    level: Key
    building: Key
    boundary: list[XY] = Field(
        default_factory=list,
        description="Actual perimeter. Never synthesize a room from its text insertion point.",
    )
    scope: Literal["in", "interface", "out", "unknown"] = "unknown"
    evidence: str = ""

    @model_validator(mode="after")
    def shape(self) -> Self:
        if self.boundary and (len(self.boundary) < 3 or not Polygon(self.boundary).is_valid):
            raise ValueError(f"Некорректная граница {self.id}")
        return self


class Node(Strict):
    id: Key
    kind: Literal["source", "junction", "terminal", "equipment"]
    system: Key
    point: XYZ
    room: str = ""
    required_room: str = ""
    phase: Literal["new", "existing", "reuse", "relocate", "remove"] = "new"
    confirmed: bool = False
    evidence: str = ""
    asset: str = Field(
        default="",
        description="Physical asset ID. Multiple representations use the same node, not separate purchases.",
    )
    assembly: Version | None = None
    issue_sheets: list[str] = []
    drawing_id: str = ""
    handle: str = ""
    attribute_tag: str = "ID"
    connection_limit: PositiveInt | None = None
    bbox: Box | None = None
    clearance: Box | None = None

    @model_validator(mode="after")
    def bounds(self) -> Self:
        for b in (self.bbox, self.clearance):
            if b and any(b[i] >= b[i + 3] for i in range(3)):
                raise ValueError("Габарит задают как xmin,ymin,zmin,xmax,ymax,zmax")
        return self


class Edge(Strict):
    id: Key
    start: Key
    end: Key
    system: Key
    kind: Literal["tray", "conduit", "drop", "cable"] = "tray"
    via: list[XYZ] = []
    measured_ends: tuple[XYZ, XYZ] | None = None
    width_mm: PositiveFloat | None = None
    height_mm: PositiveFloat | None = None
    headroom_mm: PositiveFloat | None = None
    hardware_mm: NonNegativeFloat | None = None
    usable_mm2: PositiveFloat | None = None
    max_fill_pct: Annotated[float, Field(gt=0, le=100)] | None = None
    basis: str = ""
    assembly: Version | None = None
    stock_length_mm: PositiveFloat | None = None
    phase: Literal["new", "existing", "reuse", "relocate", "remove"] = "new"


class Link(Strict):
    id: Key
    source: Key
    target: Key
    via_edges: list[Key] = Field(min_length=1)
    source_port: str = ""
    cable: str = ""
    diameter_mm: PositiveFloat | None = None
    allowance_m: NonNegativeFloat = 0
    cut_extra_pct: NonNegativeFloat = 0
    max_length_m: PositiveFloat | None = None
    evidence: str = ""


class Spec(Strict):
    position: Key
    name: Key
    key: str = Field(
        default="",
        description="Explicit equivalent type, used before fallback to name for unbranded rows",
    )
    sku: str = ""
    manufacturer: str = ""
    unit: Key = "шт."
    quantity: NonNegativeFloat | None = None
    asset: str = ""
    delivery: Literal["purchase", "in_kit", "existing", "other"] = "purchase"
    accounted_in: str | list[Key] = Field(
        default="",
        description="For other, exact position or list of positions of the owning rows in the combined schedule, e.g. СКС:9. Keep the printed volume reference in note.",
    )
    reference: str = ""
    note: str = ""
    quantity_text: str = ""


class SurveyMark(Strict):
    """Existing equipment observed on this plan. A zone has no inferred mounting coordinates."""

    mark: Key
    evidence: str = ""
    location: Literal["zone", "measured"] = "zone"
    count: PositiveInt = 1
    label: Key = "сущ."


class Interface(Strict):
    """One connection obligation per endpoint, shared by two discipline documents."""

    name: Key
    required_by: Key
    provided_by: Key
    required: list[Key] = Field(min_length=1)
    provided: list[Key] | None = None
    capacity: int | None = Field(default=None, ge=0)


class Sheet(Strict):
    id: Key
    kind: Literal["plan", "diagram", "detail", "schedule", "other"]
    pdf: str = ""
    page: PositiveInt | None = None
    required_text: list[str] = []
    rooms: list[Key] = []
    size_mm: tuple[PositiveFloat, PositiveFloat] | None = None
    drawing_id: str = ""
    layout: str = ""
    region_mm: tuple[float, float, float, float] | None = None
    exclude_mm: list[tuple[float, float, float, float]] = []
    legend_text: Key = "Экспликация помещений"
    existing: list[SurveyMark] = Field(
        default_factory=list,
        description="Survey marks on this plan, including grouped observations. Match labels inside region_mm, outside exclude_mm.",
    )


class Basis(Strict):
    kind: Literal["standard", "brief", "manufacturer", "internal", "assumption", "survey"]
    citation: Key
    revision: str = ""
    confirmed: bool = False


class Project(Strict):
    title: Key
    coordinate_basis: Key
    basis: list[Basis] = []
    rooms: list[Room] = []
    nodes: list[Node] = []
    edges: list[Edge] = []
    links: list[Link] = []
    spec: list[Spec] = []
    sheets: list[Sheet] = []
    tolerance_mm: NonNegativeFloat = 1
    compare_purchase: bool = False

    @model_validator(mode="after")
    def unique(self) -> Self:
        for name in ("rooms", "nodes", "edges", "links", "sheets", "spec"):
            records = getattr(self, name)
            ids = [r.position if name == "spec" else r.id for r in records]
            if len(set(ids)) != len(ids):
                raise ValueError(f"Повтор идентификатора в {name}")
        return self


class Placement(Strict):
    block_id: Key
    point: XYZ
    layer: Key = "0"
    attributes: dict[str, str] = {}
    rotation_deg: float = 0
    scale: PositiveFloat | None = None

"""Parsing helpers and data models for the DE1 app's profiles and shots."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import re
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    NON_BREW_TITLE_PREFIXES,
    NON_BREW_TYPES,
    VISUALIZER_SHOT_URL,
    WATER_MM_OFFSET,
    WATER_MM_TO_ML,
)

_TITLE_RE = re.compile(
    r'^profile_title[ \t]+(?:\{(?P<braced>[^\n]*)\}|"(?P<quoted>[^\n]*)"|(?P<bare>[^\n]*?))[ \t]*$',
    re.MULTILINE,
)
_HIDDEN_RE = re.compile(r"^profile_hid(?:e|den)[ \t]+(\d+)", re.MULTILINE)
_BEVERAGE_RE = re.compile(r"^beverage_type[ \t]+\{?([^\s{}]+)", re.MULTILINE)

# Port of ::profile::filename_from_title in the DE1 app (profile.tcl). The
# status endpoint reports the active profile in this form. Note the Tcl
# bracket expression's "*-\+" is a range ('*' to '+'), so '-' is kept.
_FN_STRIP_RE = re.compile(r"[\x00-\x1f;:?<>(){}\[\]|!@#$%^&*+=~`,.'\"]+")


def _last(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    match = None
    for match in pattern.finditer(text):  # noqa: B007
        pass
    return match


def filename_from_title(title: str) -> str:
    """Return the DE1 app's file-name form of a profile title."""
    name = re.sub(r"\s+", "_", title)
    name = re.sub(r"/+", "__", name)
    name = _FN_STRIP_RE.sub("", name)
    return name[:60]


@dataclass(frozen=True, slots=True)
class ProfileInfo:
    """What the integration knows about one profile file."""

    filename: str
    title: str
    hidden: bool = False
    beverage_type: str | None = None

    @property
    def slug(self) -> str:
        """Return the app's file-name form of the title."""
        return filename_from_title(self.title)

    @property
    def label_hint(self) -> str:
        """Tells profiles with the same title apart in the profile list."""
        if self.filename.startswith("profile:"):
            return self.filename.removeprefix("profile:")[:8]
        return self.filename.removesuffix(".tcl")


def parse_profile(filename: str, content: str) -> ProfileInfo:
    """Parse the title and flags from a profile's Tcl content.

    The app loads profile files with ``array set``, so when a key appears
    more than once (files saved over other profiles often have two copies of
    every key) the last one wins.
    """
    title: str | None = None
    if match := _last(_TITLE_RE, content):
        raw = match.group("braced") or match.group("quoted") or match.group("bare")
        if raw is not None:
            if match.group("bare") is not None:
                raw = re.sub(r"\\(.)", r"\1", raw)  # Tcl backslash escapes
            title = raw.strip() or None
    hidden = bool((m := _last(_HIDDEN_RE, content)) and m.group(1) != "0")
    beverage = m.group(1) if (m := _last(_BEVERAGE_RE, content)) else None
    return ProfileInfo(
        filename=filename,
        title=title or filename.removesuffix(".tcl").replace("_", " "),
        hidden=hidden,
        beverage_type=beverage,
    )


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result


def _positive(value: Any) -> float | None:
    """Return a float, treating the app's 0 / empty "not set" values as None."""
    result = _float(value)
    return result if result else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _peak(values: Any) -> float | None:
    if not isinstance(values, list):
        return None
    numbers = [n for v in values if (n := _float(v)) is not None]
    return round(max(numbers), 2) if numbers else None


def last_number(values: Any) -> float | None:
    """Return the last numeric value of a list (live shot curves)."""
    if isinstance(values, list):
        for value in reversed(values):
            if (number := _float(value)) is not None:
                return number
        return None
    return _float(values)


@dataclass(slots=True)
class MachineInfo:
    """Machine details, taken from the settings saved with each shot."""

    name: str | None = None
    model: str | None = None
    app_version: str | None = None
    firmware_version: str | None = None
    tablet_model: str | None = None


@dataclass(slots=True)
class ShotSummary:
    """The headline numbers of one shot."""

    shot_id: str
    time: datetime | None = None
    profile: str | None = None
    beverage_type: str | None = None
    dose: float | None = None
    drink_weight: float | None = None
    target_weight: float | None = None
    duration: float | None = None
    ratio: float | None = None
    enjoyment: float | None = None
    tds: float | None = None
    ey: float | None = None
    peak_pressure: float | None = None
    peak_flow: float | None = None
    bean_brand: str | None = None
    bean_type: str | None = None
    roast_level: str | None = None
    roast_date: str | None = None
    grinder_model: str | None = None
    grinder_setting: str | None = None
    notes: str | None = None
    visualizer_url: str | None = None
    # Not part of the summary output; used to seed state while the machine sleeps.
    settings: dict[str, Any] = field(default_factory=dict, repr=False)
    machine: MachineInfo = field(default_factory=MachineInfo, repr=False)

    def as_dict(self) -> dict[str, Any]:
        """Return the summary as JSON-friendly data."""
        data = asdict(self)
        data.pop("settings")
        data.pop("machine")
        data["time"] = self.time.isoformat() if self.time else None
        return data


def is_brew(beverage_type: str | None, profile: str | None) -> bool:
    """Return False for cleaning and calibration runs."""
    if beverage_type:
        return beverage_type.lower() not in NON_BREW_TYPES
    return not (profile or "").startswith(NON_BREW_TITLE_PREFIXES)


def summary_row(summary: ShotSummary) -> dict[str, Any]:
    """A shot's main numbers, for the Recent brews list."""
    return {
        "shot_id": summary.shot_id,
        "time": summary.time.isoformat() if summary.time else None,
        "profile": summary.profile,
        "beverage_type": summary.beverage_type,
        "dose": summary.dose,
        "drink_weight": summary.drink_weight,
        "ratio": summary.ratio,
        "duration": summary.duration,
        "enjoyment": summary.enjoyment,
        "visualizer_url": summary.visualizer_url,
    }


def shot_time_from_id(shot_id: str) -> datetime | None:
    """Fallback time from a shot ID (tablet local time, so only approximate)."""
    try:
        return datetime.strptime(shot_id, "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_shot(shot_id: str, data: dict[str, Any]) -> ShotSummary:
    """Build a summary from a /api/v2/shot payload."""
    meta = data.get("meta") or {}
    bean = meta.get("bean") or {}
    shot_meta = meta.get("shot") or {}
    grinder = meta.get("grinder") or {}
    profile = data.get("profile") or {}
    app = data.get("app") or {}
    settings = (app.get("data") or {}).get("settings") or {}

    clock = _float(data.get("timestamp") or data.get("clock"))
    when = datetime.fromtimestamp(clock, UTC) if clock else shot_time_from_id(shot_id)

    dose = _positive(meta.get("in"))
    drink = _positive(meta.get("out"))
    pressure = data.get("pressure") or {}
    flow = data.get("flow") or {}

    return ShotSummary(
        shot_id=shot_id,
        time=when,
        profile=_text(profile.get("title")) or _text(settings.get("profile_title")),
        beverage_type=_text(profile.get("beverage_type")),
        dose=dose,
        drink_weight=drink,
        target_weight=_positive(profile.get("target_weight")),
        duration=_positive(meta.get("time")),
        ratio=round(drink / dose, 2) if dose and drink else None,
        enjoyment=_positive(shot_meta.get("enjoyment")),
        tds=_positive(shot_meta.get("tds")),
        ey=_positive(shot_meta.get("ey")),
        peak_pressure=_peak(pressure.get("pressure") if isinstance(pressure, dict) else None),
        peak_flow=_peak(flow.get("flow") if isinstance(flow, dict) else None),
        bean_brand=_text(bean.get("brand")),
        bean_type=_text(bean.get("type")),
        roast_level=_text(bean.get("roast_level")),
        roast_date=_text(bean.get("roast_date")),
        grinder_model=_text(grinder.get("model")),
        grinder_setting=_text(grinder.get("setting")),
        notes=_text(shot_meta.get("notes")),
        settings=settings if isinstance(settings, dict) else {},
        machine=MachineInfo(
            name=_text(settings.get("machine_name")),
            model=_text(settings.get("model")),
            app_version=_text(app.get("app_version")),
            firmware_version=_text(settings.get("firmware_version_number")),
            tablet_model=_text(settings.get("tablet_model")),
        ),
    )


def parse_sdb_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalise one /api/v2/shots (SDB) row."""
    clock = _float(row.get("clock"))
    dose = _positive(row.get("grinder_dose_weight"))
    drink = _positive(row.get("drink_weight"))
    return {
        "shot_id": _text(row.get("filename")),
        "time": datetime.fromtimestamp(clock, UTC).isoformat() if clock else None,
        "profile": _text(row.get("profile_title")),
        "dose": dose,
        "drink_weight": drink,
        "target_weight": _positive(row.get("target_drink_weight")),
        "duration": _positive(row.get("extraction_time")),
        "ratio": round(drink / dose, 2) if dose and drink else None,
        "enjoyment": _positive(row.get("espresso_enjoyment")),
        "bean_brand": _text(row.get("bean_brand")),
        "bean_type": _text(row.get("bean_type")),
        "bean_notes": _text(row.get("bean_notes")),
        "grinder_model": _text(row.get("grinder_model")),
        "grinder_setting": _text(row.get("grinder_setting")),
        "notes": _text(row.get("espresso_notes")),
        "description": _text(row.get("shot_desc")),
    }


def water_ml(mm: Any) -> int | None:
    """Convert a raw tank height (mm) to millilitres, as the DE1 app does."""
    height = _float(mm)
    if height is None:
        return None
    index = max(int(height + WATER_MM_OFFSET), 0)
    return WATER_MM_TO_ML[min(index, len(WATER_MM_TO_ML) - 1)]


def parse_time(value: Any) -> datetime | None:
    """Parse an ISO time; one without a zone is in Home Assistant's time zone."""
    if not isinstance(value, str) or not value:
        return None
    when = dt_util.parse_datetime(value)
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(when)


def _decaid_curves(measurements: Any) -> tuple[float | None, float | None, float | None]:
    """Duration, peak pressure and peak flow from a Decaid shot's measurements."""
    if not isinstance(measurements, list) or not measurements:
        return None, None, None
    times: list[datetime] = []
    pressures: list[Any] = []
    flows: list[Any] = []
    for frame in measurements:
        machine = frame.get("machine") if isinstance(frame, dict) else None
        if not isinstance(machine, dict):
            continue
        if (when := parse_time(machine.get("timestamp"))) is not None:
            times.append(when)
        pressures.append(machine.get("pressure"))
        flows.append(machine.get("flow"))
    duration = round((times[-1] - times[0]).total_seconds(), 1) if len(times) > 1 else None
    return duration or None, _peak(pressures), _peak(flows)


def parse_decaid_shot(record: dict[str, Any]) -> ShotSummary:
    """Build a summary from a Decaid shot record (list item or full record).

    Only the full record (GET /api/v1/shots/{id}) has measurements, so the
    duration and peaks are None for list items.
    """
    workflow = record.get("workflow") or {}
    profile = workflow.get("profile") or {}
    context = workflow.get("context") or {}
    notes = record.get("annotations") or {}
    extras = notes.get("extras") or {}

    dose = _positive(notes.get("actualDoseWeight")) or _positive(context.get("targetDoseWeight"))
    drink = _positive(notes.get("actualYield"))
    duration, peak_pressure, peak_flow = _decaid_curves(record.get("measurements"))
    enjoyment = _positive(notes.get("enjoyment"))
    visualizer_id = _text(extras.get("visualizerId")) if isinstance(extras, dict) else None

    return ShotSummary(
        shot_id=str(record.get("id") or ""),
        time=parse_time(record.get("timestamp")),
        profile=_text(profile.get("title")),
        beverage_type=_text(profile.get("beverage_type")),
        dose=dose,
        drink_weight=drink,
        target_weight=_positive(context.get("targetYield"))
        or _positive(profile.get("target_weight")),
        duration=duration,
        ratio=round(drink / dose, 2) if dose and drink else None,
        # Decaid rates shots 0-10; the DE1 app and Visualizer use 0-100.
        enjoyment=round(enjoyment * 10, 1) if enjoyment is not None else None,
        tds=_positive(notes.get("drinkTds")),
        ey=_positive(notes.get("drinkEy")),
        peak_pressure=peak_pressure,
        peak_flow=peak_flow,
        bean_brand=_text(context.get("coffeeRoaster")),
        bean_type=_text(context.get("coffeeName")),
        grinder_model=_text(context.get("grinderModel")),
        grinder_setting=_text(context.get("grinderSetting")),
        notes=_text(notes.get("espressoNotes")),
        visualizer_url=VISUALIZER_SHOT_URL.format(id=visualizer_id) if visualizer_id else None,
    )

"""Finding and loading presets from files.

Search order:
  1. vidforge/presets/builtin/*.toml   - shipped with the package
  2. ~/.config/vidforge/presets/*.toml - yours, override built-ins by id
  3. $VIDFORGE_PRESETS/*.toml          - if the variable is set
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:  # pragma: no cover
        tomllib = None  # type: ignore[assignment]

from ..constants import APP_NAME
from ..picture import HdrPolicy
from ..sizing import SizeTarget
from ..tracks import (
    SubtitleMode,
    SubtitleStyle,
    TrackPolicy,
    parse_color,
    parse_languages,
    parse_size,
)
from .model import Engine, PassSpec, Preset, PresetError, validate_preset

BUILTIN_DIR = Path(__file__).parent / "builtin"
#: Menu section for presets that do not name one.
OTHER_GROUP = "Your presets"


def user_presets_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / APP_NAME / "presets"


def preset_dirs() -> list[Path]:
    dirs = [BUILTIN_DIR, user_presets_dir()]
    extra = os.environ.get("VIDFORGE_PRESETS")
    if extra:
        dirs.extend(Path(part) for part in extra.split(os.pathsep) if part)
    return dirs


@dataclass(slots=True)
class Registry:
    presets: list[Preset]
    errors: list[PresetError]

    def get(self, preset_id: str) -> Preset | None:
        for preset in self.presets:
            if preset.id == preset_id:
                return preset
        return None

    def grouped(self) -> list[tuple[str, list[Preset]]]:
        """Presets for the menu, section by section, without hidden ones."""
        sections: dict[str, list[Preset]] = {}
        for preset in self.presets:
            if not preset.hidden:
                title = preset.group or OTHER_GROUP
                sections.setdefault(title, []).append(preset)
        return list(sections.items())

    @property
    def ids(self) -> list[str]:
        return [preset.id for preset in self.presets]


def _as_str_tuple(value, where: str, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise PresetError(where, f"{field} must be a list of strings")
    return tuple(value)


def _parse_tracks(data: dict, source: Path | str) -> TrackPolicy:
    """Track selection fields: audio_languages, subtitle_languages, subtitles..."""
    languages = {}
    for key in ("audio_languages", "subtitle_languages"):
        value = data.get(key, [])
        if isinstance(value, str):
            value = [value]
        languages[key] = parse_languages(_as_str_tuple(value, str(source), key))
    raw_mode = str(data.get("subtitles", SubtitleMode.SOFT.value)).lower()
    try:
        mode = SubtitleMode(raw_mode)
    except ValueError:
        allowed = ", ".join(item.value for item in SubtitleMode)
        raise PresetError(
            source, f"subtitles = {raw_mode!r}; allowed: {allowed}"
        ) from None
    style = None
    raw_style = data.get("subtitle_style")
    if raw_style is not None:
        if not isinstance(raw_style, dict):
            raise PresetError(
                source, 'subtitle_style must be a table: { color = "yellow", ... }'
            )
        try:
            style = SubtitleStyle(
                color=parse_color(str(raw_style.get("color", "yellow"))),
                font=str(raw_style.get("font", "")).strip(),
                size=parse_size(raw_style.get("size", "medium")),
            )
        except ValueError as error:
            raise PresetError(source, f"subtitle_style: {error}") from None
    return TrackPolicy(
        style=style,
        audio_languages=languages["audio_languages"],
        subtitle_languages=languages["subtitle_languages"],
        subtitles=mode,
        drop_commentary=bool(data.get("drop_commentary", False)),
        external_subtitles=bool(data.get("external_subtitles", True)),
        audio_limit=max(0, int(data.get("audio_limit", 0))),
    )


def _parse_size(data: dict, source: Path | str) -> SizeTarget | None:
    raw = data.get("size")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise PresetError(source, "size must be a table: [size]")
    allowed = set(SizeTarget.__dataclass_fields__)
    for key, value in raw.items():
        if key not in allowed:
            raise PresetError(
                source, f"size: unknown field {key}; allowed: "
                + ", ".join(sorted(allowed))
            )
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PresetError(source, f"size: {key} must be a whole number")
    target = SizeTarget(**raw)
    if bool(target.movie_mb) == bool(target.mb_per_hour):
        raise PresetError(source, "size: set either movie_mb or mb_per_hour")
    if not 0 < target.min_video_kbps <= target.max_video_kbps:
        raise PresetError(source, "size: min_video_kbps must be below max_video_kbps")
    return target


def parse_preset(data: dict, source: Path | str, builtin: bool = False) -> Preset:
    if not isinstance(data, dict):
        raise PresetError(source, "expected a table of parameters")

    missing = [key for key in ("id", "name", "engine") if key not in data]
    if missing:
        raise PresetError(source, f"missing required fields: {', '.join(missing)}")

    try:
        engine = Engine(str(data["engine"]).lower())
    except ValueError:
        allowed = ", ".join(item.value for item in Engine)
        raise PresetError(
            source, f"unknown engine {data['engine']!r}; available: {allowed}"
        ) from None

    raw_passes = data.get("pass")
    if raw_passes is None:
        raise PresetError(source, "no [[pass]] defined")
    if isinstance(raw_passes, dict):
        raw_passes = [raw_passes]
    if not isinstance(raw_passes, list):
        raise PresetError(source, "[[pass]] must be a table or a list of tables")

    passes: list[PassSpec] = []
    for index, raw in enumerate(raw_passes, start=1):
        if not isinstance(raw, dict) or "args" not in raw:
            raise PresetError(source, f"pass {index}: missing args field")
        passes.append(
            PassSpec(
                args=_as_str_tuple(raw["args"], source, f"pass {index}: args"),
                label=str(raw.get("label", "")),
                analysis=bool(raw.get("analysis", False)),
                weight=float(raw.get("weight", 1.0)),
            )
        )

    tracks = _parse_tracks(data, source)
    try:
        hdr = HdrPolicy(str(data.get("hdr", HdrPolicy.SDR.value)).lower())
    except ValueError:
        raise PresetError(
            source, f"hdr = {data['hdr']!r}; allowed: sdr, keep"
        ) from None

    preset = Preset(
        id=str(data["id"]).strip().lower(),
        name=str(data["name"]).strip(),
        engine=engine,
        passes=tuple(passes),
        description=str(data.get("description", "")).strip(),
        suffix=str(data.get("suffix", "")).strip(),
        container=str(data.get("container", "mp4")).strip().lstrip("."),
        memory_per_job_mb=int(data.get("memory_per_job_mb", 1500)),
        cpu_per_job=max(1, int(data.get("cpu_per_job", 4))),
        group=str(data.get("group", "")).strip(),
        purpose=str(data.get("purpose", "")).strip(),
        hidden=bool(data.get("hidden", False)),
        hdr=hdr,
        size=_parse_size(data, source),
        order=int(data.get("order", 100)),
        source=Path(source) if not isinstance(source, str) else None,
        builtin=builtin,
        tracks=tracks,
    )
    validate_preset(preset)
    return preset


def load_file(path: Path, builtin: bool = False) -> Preset:
    if tomllib is None:  # pragma: no cover
        raise PresetError(
            path, "Python 3.11+ or the tomli package is required to read TOML"
        )
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise PresetError(path, f"could not read: {error}") from None
    except tomllib.TOMLDecodeError as error:
        raise PresetError(path, f"TOML syntax error: {error}") from None
    return parse_preset(data, path, builtin=builtin)


def load_registry(dirs: list[Path] | None = None) -> Registry:
    """Collects presets. Broken files do not abort the run; they go to errors."""
    search = dirs if dirs is not None else preset_dirs()
    found: dict[str, Preset] = {}
    errors: list[PresetError] = []

    for directory in search:
        if not directory.is_dir():
            continue
        builtin = directory == BUILTIN_DIR
        for path in sorted(directory.glob("*.toml")):
            try:
                preset = load_file(path, builtin=builtin)
            except PresetError as error:
                errors.append(error)
                continue
            # A user preset with the same id replaces the built-in one.
            found[preset.id] = preset

    presets = sorted(found.values(), key=lambda p: (p.order, p.name.lower()))
    return Registry(presets=presets, errors=errors)


def ensure_user_dir() -> Path:
    path = user_presets_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path

"""Choosing audio tracks and subtitles.

A preset describes picture and sound, while which tracks to take is decided
by the `TrackPolicy`: audio and subtitle languages, subtitle mode,
whether to drop commentary. Defaults come from the preset;
command-line flags and the wizard override them.

The choice is made up front from ffprobe, so it can be shown in
`--dry-run` before anything starts encoding. The choice is then
turned into arguments for the specific engine (`render_handbrake`,
`render_ffmpeg`), which take the place of
`{audio}`, `{subtitles}`, `{inputs}`, `{maps}` and `{burn}` in the preset
template.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class SubtitleMode(str, Enum):
    #: Subtitles are not carried over.
    NONE = "none"
    #: Carried over as separate tracks that can be toggled in the player.
    SOFT = "soft"
    #: Only forced captions for foreign-language scenes are burned in
    #: (HandBrake Foreign Audio Search). This is how the old -burn presets worked.
    FORCED = "forced"
    #: One full track in the chosen language is burned in.
    BURN = "burn"

    @property
    def title(self) -> str:
        return {
            SubtitleMode.NONE: "no subtitles",
            SubtitleMode.SOFT: "as tracks (toggled in the player)",
            SubtitleMode.FORCED: "burn forced captions only",
            SubtitleMode.BURN: "burn full subtitles",
        }[self]


# ---------------------------------------------------------------- languages

#: Language code synonyms: ISO 639-1, 639-2/B, 639-2/T and a couple of names.
_LANGUAGE_GROUPS = (
    ("rus", "ru", "russian"),
    ("eng", "en", "english"),
    ("ukr", "uk", "ukrainian"),
    ("jpn", "ja", "jp", "japanese"),
    ("ger", "deu", "de", "german"),
    ("fre", "fra", "fr", "french"),
    ("spa", "es", "spanish"),
    ("ita", "it", "italian"),
    ("chi", "zho", "zh", "chinese"),
    ("kor", "ko", "korean"),
    ("pol", "pl", "polish"),
    ("por", "pt", "portuguese"),
    ("bel", "be", "belarusian"),
    ("kaz", "kk", "kazakh"),
    ("cze", "ces", "cs", "czech"),
    ("dut", "nld", "nl", "dutch"),
    ("swe", "sv", "swedish"),
    ("fin", "fi", "finnish"),
    ("tur", "tr", "turkish"),
    ("heb", "he", "hebrew"),
    ("ara", "ar", "arabic"),
    ("hin", "hi", "hindi"),
)
_CANONICAL = {alias: group[0] for group in _LANGUAGE_GROUPS for alias in group}

#: "Language not set": such tracks are good as a fallback.
UNDEFINED = "und"


def normalize_language(raw: str | None) -> str:
    """'ru', 'RUS', 'Russian' -> 'rus'. Empty or unknown -> as is/und."""
    if not raw:
        return UNDEFINED
    value = raw.strip().lower()
    if not value:
        return UNDEFINED
    return _CANONICAL.get(value, value)


def parse_languages(raw: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """'rus, eng' or ['ru', 'en'] -> ('rus', 'eng'). 'all' -> ()."""
    if raw is None:
        return ()
    items = raw.replace(";", ",").split(",") if isinstance(raw, str) else list(raw)
    result: list[str] = []
    for item in items:
        value = str(item).strip().lower()
        if not value or value in ("all", "any", "*"):
            continue
        code = normalize_language(value)
        if code not in result:
            result.append(code)
    return tuple(result)


# ------------------------------------------------------- track description

#: Picture-based subtitle codecs: they cannot be put into MP4 as a track.
BITMAP_SUBTITLE_CODECS = frozenset(
    {"hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle",
     "dvbsub", "xsub", "dvb_teletext"}
)

_COMMENTARY_RE = re.compile(r"comment", re.IGNORECASE)
_FORCED_TITLE_RE = re.compile(r"forced|signs", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Stream:
    """One source track according to ffprobe."""

    #: Index among tracks of the same type, from zero (ffmpeg: 0:a:N, 0:s:N).
    position: int
    kind: str  # "audio" | "subtitle"
    codec: str = ""
    language: str = UNDEFINED
    title: str = ""
    channels: int = 0
    default: bool = False
    forced: bool = False
    commentary: bool = False
    #: Bits per second and bytes, when the container knows them.
    bitrate: int | None = None
    size_bytes: int | None = None

    @property
    def handbrake_number(self) -> int:
        """HandBrake numbers the tracks of each type from one."""
        return self.position + 1

    @property
    def is_bitmap(self) -> bool:
        return self.codec in BITMAP_SUBTITLE_CODECS

    @property
    def kind_label(self) -> str:
        """For subtitles: text (can be recoloured) or bitmap."""
        return "bitmap" if self.is_bitmap else "text"

    @property
    def looks_forced(self) -> bool:
        return self.forced or bool(_FORCED_TITLE_RE.search(self.title))

    def describe(self) -> str:
        parts = [self.language]
        if self.codec:
            parts.append(self.codec)
        if self.channels:
            parts.append(f"{self.channels}ch")
        text = " ".join(parts)
        if self.title:
            text += f' "{self.title}"'
        if self.kind == "subtitle":
            text += f" [{self.kind_label}]"
            if self.looks_forced:
                text += " [forced]"
        if self.commentary:
            text += " [commentary]"
        return text


@dataclass(frozen=True, slots=True)
class SourceTracks:
    """All source tracks we are interested in."""

    audio: tuple[Stream, ...] = ()
    subtitles: tuple[Stream, ...] = ()
    #: The video stream carries closed captions: HandBrake shows them as
    #: an extra subtitle track and the numbering may shift.
    closed_captions: bool = False


def _number(raw) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def streams_from_ffprobe(data: dict) -> SourceTracks:
    """Parses the JSON of `ffprobe -show_streams`."""
    audio: list[Stream] = []
    subtitles: list[Stream] = []
    captions = False
    for raw in data.get("streams") or []:
        kind = raw.get("codec_type")
        tags = {str(k).lower(): str(v) for k, v in (raw.get("tags") or {}).items()}
        disposition = raw.get("disposition") or {}
        if kind == "video":
            if raw.get("closed_captions"):
                captions = True
            continue
        if kind not in ("audio", "subtitle"):
            continue
        title = tags.get("title", "")
        target = audio if kind == "audio" else subtitles
        target.append(
            Stream(
                position=len(target),
                kind=kind,
                codec=str(raw.get("codec_name") or ""),
                language=normalize_language(tags.get("language")),
                title=title,
                channels=int(raw.get("channels") or 0),
                default=bool(disposition.get("default")),
                forced=bool(disposition.get("forced")),
                commentary=bool(disposition.get("comment"))
                or bool(_COMMENTARY_RE.search(title)),
                bitrate=_number(raw.get("bit_rate"))
                or _number(tags.get("bps") or tags.get("bps-eng")),
                size_bytes=_number(
                    tags.get("number_of_bytes") or tags.get("number_of_bytes-eng")
                ),
            )
        )
    return SourceTracks(tuple(audio), tuple(subtitles), captions)


# ------------------------------------------------------- external subtitles

EXTERNAL_SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa"})
_SUB_DIR_NAMES = ("subs", "sub", "subtitles")


@dataclass(frozen=True, slots=True)
class ExternalSubtitle:
    path: Path
    language: str = UNDEFINED
    forced: bool = False
    #: The part of the name after the video title: ".rus.forced.ass". It is how
    #: an external file chosen in the wizard is recognised in other episodes.
    tail: str = ""

    @property
    def is_text(self) -> bool:
        return True

    @property
    def format(self) -> str:
        """'srt' or 'ssa' (HandBrake reads ASS and SSA with one option)."""
        return "srt" if self.path.suffix.lower() == ".srt" else "ssa"

    def describe(self) -> str:
        kind = self.path.suffix.lstrip(".").lower()
        text = f'{self.language} {kind} [text] "{self.path.name}"'
        if self.forced:
            text += " [forced]"
        return text


def find_external_subtitles(video: Path) -> list[ExternalSubtitle]:
    """Finds `Movie.srt`, `Movie.rus.srt`, `Movie.forced.ru.ass`, also in Subs/."""
    folders = [video.parent]
    try:
        for entry in video.parent.iterdir():
            if entry.is_dir() and entry.name.lower() in _SUB_DIR_NAMES:
                folders.append(entry)
    except OSError:
        pass

    stem = video.stem
    found: list[ExternalSubtitle] = []
    for folder in folders:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() not in EXTERNAL_SUBTITLE_EXTENSIONS:
                continue
            if not entry.is_file():
                continue
            name = entry.name[: -len(entry.suffix)]
            if name != stem and not name.startswith(stem + "."):
                continue
            language = UNDEFINED
            forced = False
            for part in name[len(stem):].split("."):
                lowered = part.strip().lower()
                if not lowered:
                    continue
                if lowered in ("forced", "signs"):
                    forced = True
                elif lowered in _CANONICAL or re.fullmatch(r"[a-z]{3}", lowered):
                    language = normalize_language(lowered)
            found.append(
                ExternalSubtitle(
                    entry, language, forced, tail=entry.name[len(stem):]
                )
            )
    return found


# ---------------------------------------------------------------- policy


@dataclass(frozen=True, slots=True)
class TrackPick:
    """A specific track chosen in the wizard or by a flag.

    In the wizard a track is chosen from a sample (the first episode), and the
    same one is looked up in the other files: same language, same format where
    possible, title and forced flag. The --audio-track/--sub-track flags just
    give the track number.
    """

    kind: str  # "audio" | "subtitle"
    #: Track number within its type, from zero; if set, nothing else matters.
    position: int | None = None
    language: str = UNDEFINED
    codec: str = ""
    title: str = ""
    forced: bool = False
    #: For an external file: the name tail (".rus.ass"), otherwise empty.
    external_tail: str = ""

    @classmethod
    def of(cls, item: Stream | ExternalSubtitle) -> TrackPick:
        if isinstance(item, ExternalSubtitle):
            return cls(
                "subtitle", language=item.language, forced=item.forced,
                external_tail=item.tail or item.path.name,
            )
        return cls(
            item.kind, language=item.language, codec=item.codec,
            title=item.title, forced=item.looks_forced,
        )

    @property
    def is_external(self) -> bool:
        return bool(self.external_tail)

    def match(self, streams: tuple[Stream, ...] | list[Stream]) -> Stream | None:
        if self.position is not None:
            return next((s for s in streams if s.position == self.position), None)
        best: Stream | None = None
        best_score = -1
        for stream in streams:
            if stream.language != self.language:
                continue
            score = (
                (2 if stream.codec == self.codec else 0)
                + (2 if stream.title == self.title else 0)
                + (1 if stream.looks_forced == self.forced else 0)
            )
            if score > best_score:
                best, best_score = stream, score
        return best

    def match_external(
        self, files: list[ExternalSubtitle]
    ) -> ExternalSubtitle | None:
        exact = next((f for f in files if f.tail == self.external_tail), None)
        if exact is not None:
            return exact
        suffix = Path(self.external_tail).suffix.lower()
        return next(
            (
                f for f in files
                if f.language == self.language
                and f.forced == self.forced
                and f.path.suffix.lower() == suffix
            ),
            None,
        )

    def describe(self) -> str:
        if self.position is not None:
            return f"#{self.position + 1}"
        if self.is_external:
            return f"file *{self.external_tail}"
        text = self.language
        if self.codec:
            text += f" {self.codec}"
        if self.title:
            text += f' "{self.title}"'
        if self.forced:
            text += " [forced]"
        return text


# ------------------------------------------------------------- style


#: Named colours for burning: name -> RRGGBB.
NAMED_COLORS = {
    "yellow": "FFFF00",
    "white": "FFFFFF",
    "cyan": "00FFFF",
    "green": "00FF00",
}

#: Font size: height in pixels for a 720-line frame.
NAMED_SIZES = {"small": 40, "medium": 48, "large": 60}


def parse_color(raw: str) -> str:
    """'yellow', '#FFCC00', 'ffcc00' -> 'FFCC00'."""
    value = raw.strip().lower()
    if value in NAMED_COLORS:
        return NAMED_COLORS[value]
    value = value.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{6}", value):
        return value.upper()
    raise ValueError(
        f"unknown colour {raw!r}: yellow, white, cyan, green or #RRGGBB"
    )


def parse_size(raw: str | int) -> int:
    value = str(raw).strip().lower()
    if value in NAMED_SIZES:
        return NAMED_SIZES[value]
    if value.isdigit() and 10 <= int(value) <= 200:
        return int(value)
    raise ValueError(
        f"unknown size {raw!r}: small, medium, large or a number 10-200"
    )


@dataclass(frozen=True, slots=True)
class SubtitleStyle:
    """How burned text subtitles look.

    Applies only to text subtitles (SRT, ASS): bitmap PGS/VobSub are
    pictures, their colour and font cannot be changed.
    """

    color: str = "FFFF00"  # RRGGBB
    font: str = ""  # empty: keep the font
    size: int = 48  # pixels for a 720-line frame

    def describe(self) -> str:
        name = next(
            (k for k, v in NAMED_COLORS.items() if v == self.color and k.isascii()),
            f"#{self.color}",
        )
        parts = [name, f"{self.size}px@720p"]
        if self.font:
            parts.insert(1, self.font)
        return ", ".join(parts)

    @property
    def ass_colour(self) -> str:
        """ASS stores colour as &HAABBGGRR."""
        rr, gg, bb = self.color[0:2], self.color[2:4], self.color[4:6]
        return f"&H00{bb}{gg}{rr}"


def restyle_ass(text: str, style: SubtitleStyle, plain: bool) -> str:
    """Recolours the styles of an ASS file.

    plain=True: the subtitles came from SRT and have one default style,
    so set colour, font, size and a black outline for readability.
    plain=False: a real styled ASS: change only colour and font,
    keep the sizes and positions as the author intended.
    """
    lines = text.splitlines()
    play_res_y = 288
    for line in lines:
        match = re.match(r"\s*PlayResY\s*:\s*(\d+)", line, re.IGNORECASE)
        if match:
            play_res_y = int(match.group(1)) or 288
    size = max(1, round(style.size * play_res_y / 720))

    out: list[str] = []
    in_styles = False
    fields: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_styles = stripped.lower() in ("[v4+ styles]", "[v4 styles]")
            fields = []
        elif in_styles and stripped.lower().startswith("format:"):
            fields = [f.strip().lower() for f in stripped[7:].split(",")]
        elif in_styles and fields and stripped.lower().startswith("style:"):
            values = [v.strip() for v in stripped[6:].split(",", len(fields) - 1)]
            changes = {"primarycolour": style.ass_colour}
            if style.font:
                changes["fontname"] = style.font
            if plain:
                changes.update({
                    "fontsize": str(size),
                    "outlinecolour": "&H00000000",
                    "backcolour": "&H80000000",
                    "borderstyle": "1",
                    "outline": str(max(1, round(size / 16))),
                    "shadow": "1",
                })
            for name, value in changes.items():
                if name in fields and fields.index(name) < len(values):
                    values[fields.index(name)] = value
            line = "Style: " + ",".join(values)
        out.append(line)
    return "\n".join(out) + "\n"


@dataclass(frozen=True, slots=True)
class TrackPolicy:
    """Which tracks to take. An empty language list means "all"."""

    audio_languages: tuple[str, ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    subtitles: SubtitleMode = SubtitleMode.SOFT
    #: Commentary tracks are kept unless asked otherwise: by default every
    #: track of every file is carried over.
    drop_commentary: bool = False
    external_subtitles: bool = True
    #: How many audio tracks to keep, 0 means no limit.
    audio_limit: int = 0
    #: Specific tracks; if set, languages serve only as a fallback.
    audio_picks: tuple[TrackPick, ...] = ()
    subtitle_picks: tuple[TrackPick, ...] = ()
    #: Burn styling; None means as in the subtitles themselves.
    style: SubtitleStyle | None = None

    def describe(self) -> str:
        if self.audio_picks:
            audio = "; ".join(p.describe() for p in self.audio_picks)
        else:
            audio = ", ".join(self.audio_languages) or "all"
        if self.audio_limit:
            audio += f", at most {self.audio_limit}"
        subs = self.subtitles.title
        if self.subtitles in (SubtitleMode.SOFT, SubtitleMode.BURN):
            if self.subtitle_picks:
                picks = "; ".join(p.describe() for p in self.subtitle_picks)
                subs += f" ({picks})"
            else:
                subs += f" ({', '.join(self.subtitle_languages) or 'any language'})"
            if self.subtitles is SubtitleMode.BURN and self.style:
                subs += f", style: {self.style.describe()}"
        text = f"audio: {audio}; subtitles: {subs}"
        if self.drop_commentary:
            text += "; without commentary"
        return text


@dataclass(slots=True)
class TrackSelection:
    """Result of the selection for one file."""

    audio: list[Stream] = field(default_factory=list)
    subtitles: list[Stream] = field(default_factory=list)
    external: list[ExternalSubtitle] = field(default_factory=list)
    mode: SubtitleMode = SubtitleMode.SOFT
    #: What did not go as requested. Shown in --dry-run and written to the log.
    notes: list[str] = field(default_factory=list)
    #: Chosen bitmap subtitle tracks that MP4 cannot hold.
    lost_subtitles: int = 0
    #: ffprobe unavailable: no selection was made, the engine decides.
    unknown: bool = False

    @property
    def burned(self) -> Stream | ExternalSubtitle | None:
        if self.mode is not SubtitleMode.BURN:
            return None
        if self.external:
            return self.external[0]
        return self.subtitles[0] if self.subtitles else None

    def describe(self) -> list[str]:
        if self.unknown:
            return ["tracks not determined (no ffprobe): the engine will choose"]
        lines: list[str] = []
        if self.audio:
            lines.append("audio: " + "; ".join(
                f"#{s.handbrake_number} {s.describe()}" for s in self.audio
            ))
        else:
            lines.append("audio: none")
        if self.mode is SubtitleMode.NONE:
            lines.append("subtitles: none")
        elif self.mode is SubtitleMode.FORCED:
            lines.append("subtitles: burn forced captions (HandBrake search)")
        elif self.mode is SubtitleMode.BURN:
            chosen = self.burned
            if chosen is None:
                lines.append("subtitles: nothing to burn")
            elif isinstance(chosen, ExternalSubtitle):
                lines.append(f"burn: file {chosen.describe()}")
            else:
                lines.append(f"burn: #{chosen.handbrake_number} {chosen.describe()}")
        else:
            items = [f"#{s.handbrake_number} {s.describe()}" for s in self.subtitles]
            items += [f"file {e.describe()}" for e in self.external]
            lines.append("subtitles: " + ("; ".join(items) if items else "none"))
        lines.extend(f"! {note}" for note in self.notes)
        return lines


def _by_language(
    items: list, languages: tuple[str, ...]
) -> tuple[list, list[str]]:
    """Keeps tracks matching the languages, in order of language preference."""
    if not languages:
        return list(items), []
    picked: list = []
    for language in languages:
        picked.extend(item for item in items if item.language == language)
    missing = [
        lang for lang in languages
        if not any(item.language == lang for item in items)
    ]
    return picked, missing


def select_tracks(
    policy: TrackPolicy,
    source: SourceTracks | None,
    external: list[ExternalSubtitle] | None = None,
    container: str = "mp4",
) -> TrackSelection:
    selection = TrackSelection(mode=policy.subtitles)
    if source is None:
        selection.unknown = True
        return selection
    external = list(external or []) if policy.external_subtitles else []

    # ---- audio --------------------------------------------------------
    picked_audio: list[Stream] = []
    for pick in policy.audio_picks:
        stream = pick.match(source.audio)
        if stream is None:
            selection.notes.append(f"no audio track {pick.describe()}")
        elif stream not in picked_audio:
            picked_audio.append(stream)
    candidates = list(source.audio)
    if policy.drop_commentary:
        without = [s for s in candidates if not s.commentary]
        if without:
            candidates = without
    audio, missing = _by_language(candidates, policy.audio_languages)
    if policy.audio_languages and not audio and candidates:
        fallback = next(
            (s for s in candidates if s.language == UNDEFINED), candidates[0]
        )
        audio = [fallback]
        selection.notes.append(
            f"no audio in {', '.join(policy.audio_languages)}, "
            f"took track #{fallback.handbrake_number} ({fallback.language})"
        )
    elif missing and audio:
        selection.notes.append(f"no audio in {', '.join(missing)}")
    if picked_audio:
        audio = picked_audio
    elif policy.audio_picks:
        selection.notes.append("chosen audio not found, picked by language")
    if policy.audio_limit and len(audio) > policy.audio_limit:
        if not policy.audio_languages:
            # Without language preferences, the default track goes first.
            audio.sort(key=lambda s: not s.default)
        audio = audio[: policy.audio_limit]
    selection.audio = audio

    # ---- subtitles ----------------------------------------------------
    mode = policy.subtitles
    if mode in (SubtitleMode.NONE, SubtitleMode.FORCED):
        return selection

    if policy.subtitle_picks:
        internal_picked: list[Stream] = []
        external_picked: list[ExternalSubtitle] = []
        for pick in policy.subtitle_picks:
            if pick.is_external:
                found = pick.match_external(external)
                target: list = external_picked
            else:
                found = pick.match(source.subtitles)
                target = internal_picked
            if found is None:
                selection.notes.append(f"no subtitles {pick.describe()}")
            elif found not in target:
                target.append(found)
        if mode is SubtitleMode.BURN:
            first = policy.subtitle_picks[0]
            if first.is_external and external_picked:
                selection.external = external_picked[:1]
            elif internal_picked:
                selection.subtitles = internal_picked[:1]
            elif external_picked:
                selection.external = external_picked[:1]
            if selection.burned is not None:
                return selection
            selection.notes.append("chosen subtitles not found, picking by language")
        else:
            if container == "mp4":
                bitmap = [s for s in internal_picked if s.is_bitmap]
                if bitmap:
                    selection.lost_subtitles = len(bitmap)
                    selection.notes.append(
                        "bitmap subtitles do not fit into MP4 and were skipped"
                    )
                internal_picked = [s for s in internal_picked if not s.is_bitmap]
            selection.subtitles = internal_picked
            selection.external = external_picked
            return selection

    internal, _ = _by_language(list(source.subtitles), policy.subtitle_languages)
    outside, _ = _by_language(external, policy.subtitle_languages)
    if policy.subtitle_languages:
        # An external file without a language in its name counts as a match:
        # it was put next to the movie on purpose.
        outside += [e for e in external if e.language == UNDEFINED]

    if mode is SubtitleMode.SOFT:
        if container == "mp4":
            bitmap = [s for s in internal if s.is_bitmap]
            if bitmap:
                selection.lost_subtitles = len(bitmap)
                selection.notes.append(
                    f"{len(bitmap)} PGS/VobSub track(s) do not fit into MP4 "
                    "and were skipped: burn them (--subs burn) or use an MKV "
                    "preset (archive-mkv-h265)"
                )
            internal = [s for s in internal if not s.is_bitmap]
        selection.subtitles = internal
        selection.external = outside
        if policy.subtitle_languages and not internal and not outside:
            selection.notes.append(
                f"no subtitles in {', '.join(policy.subtitle_languages)}"
            )
        return selection

    # BURN: one track. Full beats forced, an external file beats an
    # embedded one, since it was put there for this very movie.
    full_external = [e for e in outside if not e.forced]
    full_internal = [s for s in internal if not s.looks_forced]
    if full_external:
        selection.external = [full_external[0]]
    elif full_internal:
        selection.subtitles = [full_internal[0]]
    elif outside:
        selection.external = [outside[0]]
    elif internal:
        selection.subtitles = [internal[0]]
    else:
        wanted = ", ".join(policy.subtitle_languages) or "any language"
        selection.notes.append(f"no subtitles in {wanted}: nothing to burn")
    return selection


# ----------------------------------------------------- engine arguments

#: Placeholders that expand into several arguments.
TRACK_PLACEHOLDERS = frozenset({"{audio}", "{subtitles}", "{maps}", "{inputs}"})
SPLICE_PLACEHOLDERS = TRACK_PLACEHOLDERS | {"{filters}"}


def _safe_link(
    target: Path, linkdir: Path, name: str, allow_copy: bool = True
) -> Path | None:
    """A link to the file with a safe name.

    HandBrake splits --srt-file on commas, and ffmpeg's subtitles filter
    trips over colons and quotes. A link from a temporary folder
    solves both problems without touching the user's files.
    """
    link = linkdir / f"{name}{target.suffix.lower()}"
    try:
        os.symlink(target, link)
    except OSError:
        if not allow_copy:
            return None
        shutil.copyfile(target, link)
    return link


def render_handbrake(
    selection: TrackSelection, linkdir: Path
) -> dict[str, list[str]]:
    if selection.unknown:
        # Without ffprobe, behave as before: all tracks in order.
        every = ",".join(str(i) for i in range(1, 21))
        subs: list[str] = []
        if selection.mode is SubtitleMode.SOFT:
            subs = ["--subtitle", every]
        elif selection.mode is SubtitleMode.FORCED:
            subs = ["--subtitle", "scan", "-F", "--subtitle-burned"]
        elif selection.mode is SubtitleMode.BURN:
            subs = ["--subtitle", "1", "--subtitle-burned"]
        return {"{audio}": ["--audio", every], "{subtitles}": subs}

    audio = (
        ["--audio", ",".join(str(s.handbrake_number) for s in selection.audio)]
        if selection.audio else ["--audio", "none"]
    )

    subs = []
    mode = selection.mode
    if mode is SubtitleMode.FORCED:
        subs = ["--subtitle", "scan", "-F", "--subtitle-burned"]
    elif mode is SubtitleMode.BURN:
        chosen = selection.burned
        if isinstance(chosen, ExternalSubtitle):
            link = _safe_link(chosen.path, linkdir, "burn")
            subs = [
                "--subtitle", "none",
                f"--{chosen.format}-file", str(link),
                f"--{chosen.format}-lang", chosen.language,
                f"--{chosen.format}-burn",
            ]
        elif chosen is not None:
            subs = [
                "--subtitle", str(chosen.handbrake_number),
                "--subtitle-burned",
            ]
        else:
            subs = ["--subtitle", "none"]
    elif mode is SubtitleMode.SOFT:
        if selection.subtitles:
            subs = [
                "--subtitle",
                ",".join(str(s.handbrake_number) for s in selection.subtitles),
            ]
        else:
            subs = ["--subtitle", "none"]
        for fmt in ("srt", "ssa"):
            files = [e for e in selection.external if e.format == fmt]
            if not files:
                continue
            links = [
                _safe_link(e.path, linkdir, f"{fmt}{i}")
                for i, e in enumerate(files)
            ]
            subs += [
                f"--{fmt}-file", ",".join(str(p) for p in links),
                f"--{fmt}-lang", ",".join(e.language for e in files),
            ]
    else:
        subs = ["--subtitle", "none"]
    return {"{audio}": audio, "{subtitles}": subs}


_TEXT_SUBTITLE_CODECS = frozenset(
    {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
)

#: Audio codecs that can be copied into MP4 as they are.
MP4_AUDIO_COPY_CODECS = frozenset(
    {"aac", "ac3", "eac3", "mp3", "alac", "flac", "opus", "dts"}
)


def _mp4_audio_fallback(stream: Stream, index: int) -> list[str]:
    """Encoder for an audio track that cannot be copied into MP4.

    PCM becomes FLAC (lossless, much smaller). Everything else (TrueHD,
    Vorbis, ...) becomes E-AC-3 640k, or AAC when there are more than six
    channels, since the E-AC-3 encoder stops at 5.1.
    """
    if stream.codec.startswith("pcm_"):
        return [f"-c:a:{index}", "flac"]
    if stream.channels <= 6:
        return [f"-c:a:{index}", "eac3", f"-b:a:{index}", "640k"]
    return [f"-c:a:{index}", "aac", f"-b:a:{index}", f"{64 * stream.channels}k"]


def _subtitle_codec(codec: str, container: str) -> str:
    if container == "mp4":
        return "mov_text"
    # MKV cannot hold MP4 timed text; everything else is copied as is.
    return "srt" if codec == "mov_text" else "copy"


def text_encoding(path: Path) -> str | None:
    """None for UTF-8, otherwise the guess for a Cyrillic text file."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        raw.decode("utf-8")
        return None
    except UnicodeDecodeError:
        return "CP1251"


def _filter_escape(path: str) -> str:
    """Escaping a value for an ffmpeg filter (two levels)."""
    value = path
    for char in ("\\", "'", ":"):
        value = value.replace(char, "\\" + char)
    for char in ("\\", "'", "[", "]", ",", ";"):
        value = value.replace(char, "\\" + char)
    return value


def render_ffmpeg(
    selection: TrackSelection,
    source: Path,
    linkdir: Path,
    container: str = "mp4",
    copy_audio: bool = False,
    extra_inputs: bool = False,
) -> tuple[dict[str, list[str]], str]:
    """Returns the expansions for {inputs} and {maps}, and the string for {burn}.

    copy_audio: the preset copies audio (-c:a copy); tracks MP4 cannot hold
    get their own encoder. extra_inputs: the preset has {inputs}, so external
    subtitle files can be added as tracks.
    """
    if selection.unknown:
        # Without ffprobe no maps are set: ffmpeg picks the stream itself.
        return {"{inputs}": [], "{maps}": []}, ""

    inputs: list[str] = []
    maps = ["-map", "0:V:0"]
    codecs: list[str] = []
    reencoded: list[str] = []
    for index, stream in enumerate(selection.audio):
        maps += ["-map", f"0:a:{stream.position}"]
        if (
            copy_audio
            and container == "mp4"
            and stream.codec not in MP4_AUDIO_COPY_CODECS
        ):
            codecs += _mp4_audio_fallback(stream, index)
            reencoded.append(f"#{stream.handbrake_number} {stream.codec}")
    if reencoded:
        selection.notes.append(
            f"audio {', '.join(reencoded)} cannot be copied into MP4 "
            "and is re-encoded"
        )

    burn = ""
    mode = selection.mode
    if mode is SubtitleMode.SOFT:
        usable = [
            s for s in selection.subtitles
            if container != "mp4" or s.codec in _TEXT_SUBTITLE_CODECS
        ]
        dropped = len(selection.subtitles) - len(usable)
        if dropped:
            selection.notes.append(
                f"ffmpeg: {dropped} subtitle track(s) cannot be put into {container}"
            )
        out = 0
        for stream in usable:
            maps += ["-map", f"0:s:{stream.position}"]
            codecs += [f"-c:s:{out}", _subtitle_codec(stream.codec, container)]
            out += 1
        if selection.external and not extra_inputs:
            selection.notes.append(
                "this ffmpeg preset does not embed external .srt/.ass as a track "
                "(burning works: --subs burn)"
            )
        elif selection.external:
            for number, item in enumerate(selection.external, start=1):
                link = _safe_link(item.path, linkdir, f"external{number}")
                encoding = text_encoding(item.path)
                if encoding:
                    inputs += ["-sub_charenc", encoding]
                inputs += ["-i", str(link)]
                maps += ["-map", f"{number}:s:0"]
                if container == "mp4":
                    codec = "mov_text"
                else:
                    # Re-encoded rather than copied, so cp1251 becomes UTF-8.
                    codec = "srt" if item.format == "srt" else "ass"
                codecs += [
                    f"-c:s:{out}", codec,
                    f"-metadata:s:s:{out}", f"language={item.language}",
                ]
                if item.forced:
                    codecs += [f"-disposition:s:{out}", "forced"]
                out += 1
    elif mode is SubtitleMode.FORCED:
        selection.notes.append(
            "ffmpeg cannot search for forced captions: subtitles are not carried over"
        )
    elif mode is SubtitleMode.BURN:
        chosen = selection.burned
        if isinstance(chosen, ExternalSubtitle):
            link = _safe_link(chosen.path, linkdir, "burn")
            burn = f",subtitles=filename={_filter_escape(str(link))}"
        elif chosen is not None:
            if chosen.is_bitmap:
                selection.notes.append(
                    "the ffmpeg preset does not burn PGS/VobSub: use a "
                    "HandBrake preset"
                )
            else:
                # Video is not copied: without a link, use the real path.
                link = _safe_link(source, linkdir, "source", allow_copy=False)
                burn = (
                    f",subtitles=filename={_filter_escape(str(link or source))}"
                    f":si={chosen.position}"
                )
    if container == "mkv":
        # Fonts attached to the source, which styled ASS subtitles rely on.
        maps += ["-map", "0:t?"]
    return {"{inputs}": inputs, "{maps}": maps + codecs}, burn

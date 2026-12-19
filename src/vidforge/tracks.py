"""Выбор звуковых дорожек и субтитров.

Пресет описывает картинку и звук, а какие именно дорожки брать, решает
политика `TrackPolicy`: языки звука и субтитров, режим субтитров,
выбрасывать ли комментарии. Значения по умолчанию берутся из пресета,
флаги командной строки и мастер их перекрывают.

Выбор делается по ffprobe заранее, поэтому его можно показать в
`--dry-run` до того, как что-то начнёт кодироваться. Дальше выбор
превращается в аргументы конкретного движка (`render_handbrake`,
`render_ffmpeg`), которые встают в шаблон пресета на место
`{audio}`, `{subtitles}`, `{maps}` и `{burn}`.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class SubtitleMode(str, Enum):
    #: Субтитры не переносятся.
    NONE = "none"
    #: Переносятся отдельными дорожками, их можно включать и выключать.
    SOFT = "soft"
    #: Впечатываются только forced-надписи для иноязычных сцен
    #: (HandBrake Foreign Audio Search). Так работали старые -burn пресеты.
    FORCED = "forced"
    #: Впечатывается одна полная дорожка на выбранном языке.
    BURN = "burn"

    @property
    def title(self) -> str:
        return {
            SubtitleMode.NONE: "без субтитров",
            SubtitleMode.SOFT: "дорожками (включаются в плеере)",
            SubtitleMode.FORCED: "прожечь только forced-надписи",
            SubtitleMode.BURN: "прожечь полные субтитры",
        }[self]


# ---------------------------------------------------------------- языки

#: Синонимы кодов языков: ISO 639-1, 639-2/B, 639-2/T и пара названий.
_LANGUAGE_GROUPS = (
    ("rus", "ru", "russian", "рус"),
    ("eng", "en", "english", "англ"),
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

#: «Язык не указан» — такие дорожки годятся как запасной вариант.
UNDEFINED = "und"


def normalize_language(raw: str | None) -> str:
    """'ru', 'RUS', 'Russian' -> 'rus'. Пусто или неизвестно -> как есть/und."""
    if not raw:
        return UNDEFINED
    value = raw.strip().lower()
    if not value:
        return UNDEFINED
    return _CANONICAL.get(value, value)


def parse_languages(raw: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """'rus, eng' или ['ru', 'en'] -> ('rus', 'eng'). 'all'/'все' -> ()."""
    if raw is None:
        return ()
    items = raw.replace(";", ",").split(",") if isinstance(raw, str) else list(raw)
    result: list[str] = []
    for item in items:
        value = str(item).strip().lower()
        if not value or value in ("all", "any", "все", "*"):
            continue
        code = normalize_language(value)
        if code not in result:
            result.append(code)
    return tuple(result)


# ------------------------------------------------------- описание дорожек

#: Кодеки субтитров-картинок: в MP4 дорожкой их не положить.
BITMAP_SUBTITLE_CODECS = frozenset(
    {"hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle",
     "dvbsub", "xsub", "dvb_teletext"}
)

_COMMENTARY_RE = re.compile(r"comment|коммент", re.IGNORECASE)
_FORCED_TITLE_RE = re.compile(r"forced|надпис|signs", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Stream:
    """Одна дорожка исходника по данным ffprobe."""

    #: Номер среди дорожек того же типа, с нуля (ffmpeg: 0:a:N, 0:s:N).
    position: int
    kind: str  # "audio" | "subtitle"
    codec: str = ""
    language: str = UNDEFINED
    title: str = ""
    channels: int = 0
    default: bool = False
    forced: bool = False
    commentary: bool = False

    @property
    def handbrake_number(self) -> int:
        """HandBrake нумерует дорожки каждого типа с единицы."""
        return self.position + 1

    @property
    def is_bitmap(self) -> bool:
        return self.codec in BITMAP_SUBTITLE_CODECS

    @property
    def kind_label(self) -> str:
        """Для субтитров: текстовые (можно перекрасить) или графические."""
        return "графика" if self.is_bitmap else "текст"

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
            text += f" «{self.title}»"
        if self.kind == "subtitle":
            text += f" [{self.kind_label}]"
            if self.looks_forced:
                text += " [forced]"
        if self.commentary:
            text += " [комментарий]"
        return text


@dataclass(frozen=True, slots=True)
class SourceTracks:
    """Все дорожки исходника, которые нас интересуют."""

    audio: tuple[Stream, ...] = ()
    subtitles: tuple[Stream, ...] = ()
    #: В видеопотоке есть closed captions: HandBrake покажет их как
    #: лишнюю дорожку субтитров и номера могут сдвинуться.
    closed_captions: bool = False


def streams_from_ffprobe(data: dict) -> SourceTracks:
    """Разбирает JSON `ffprobe -show_streams`."""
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
            )
        )
    return SourceTracks(tuple(audio), tuple(subtitles), captions)


# ------------------------------------------------------- внешние субтитры

EXTERNAL_SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa"})
_SUB_DIR_NAMES = ("subs", "sub", "subtitles", "субтитры")


@dataclass(frozen=True, slots=True)
class ExternalSubtitle:
    path: Path
    language: str = UNDEFINED
    forced: bool = False
    #: Часть имени после названия видео: «.rus.forced.ass». По ней внешний
    #: файл, выбранный в мастере, узнаётся в соседних сериях.
    tail: str = ""

    @property
    def is_text(self) -> bool:
        return True

    @property
    def format(self) -> str:
        """'srt' или 'ssa' (ASS и SSA HandBrake читает одним ключом)."""
        return "srt" if self.path.suffix.lower() == ".srt" else "ssa"

    def describe(self) -> str:
        kind = self.path.suffix.lstrip(".").lower()
        text = f"{self.language} {kind} [текст] «{self.path.name}»"
        if self.forced:
            text += " [forced]"
        return text


def find_external_subtitles(video: Path) -> list[ExternalSubtitle]:
    """Ищет `Фильм.srt`, `Фильм.rus.srt`, `Фильм.forced.ru.ass` и то же в Subs/."""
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
                if lowered in ("forced", "signs", "надписи"):
                    forced = True
                elif lowered in _CANONICAL or re.fullmatch(r"[a-z]{3}", lowered):
                    language = normalize_language(lowered)
            found.append(
                ExternalSubtitle(
                    entry, language, forced, tail=entry.name[len(stem):]
                )
            )
    return found


# ---------------------------------------------------------------- политика


@dataclass(frozen=True, slots=True)
class TrackPick:
    """Конкретная дорожка, выбранная в мастере или флагом.

    В мастере дорожку выбирают по образцу из первой серии, а в остальных
    файлах ищется такая же: тот же язык, по возможности тот же формат,
    название и признак forced. Флаги --audio-track/--sub-track задают
    просто номер дорожки.
    """

    kind: str  # "audio" | "subtitle"
    #: Номер дорожки своего типа с нуля; если задан, остальное не важно.
    position: int | None = None
    language: str = UNDEFINED
    codec: str = ""
    title: str = ""
    forced: bool = False
    #: Для внешнего файла — хвост имени («.rus.ass»), иначе пусто.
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
            return f"файл *{self.external_tail}"
        text = self.language
        if self.codec:
            text += f" {self.codec}"
        if self.title:
            text += f" «{self.title}»"
        if self.forced:
            text += " [forced]"
        return text


# ------------------------------------------------------------- стиль


#: Именованные цвета для прожига: имя -> RRGGBB.
NAMED_COLORS = {
    "yellow": "FFFF00", "жёлтый": "FFFF00", "желтый": "FFFF00",
    "white": "FFFFFF", "белый": "FFFFFF",
    "cyan": "00FFFF", "голубой": "00FFFF",
    "green": "00FF00", "зелёный": "00FF00", "зеленый": "00FF00",
}

#: Размер шрифта — высота в пикселях для кадра 720 строк.
NAMED_SIZES = {"small": 40, "medium": 48, "large": 60,
               "мелкий": 40, "средний": 48, "крупный": 60}


def parse_color(raw: str) -> str:
    """'yellow', 'жёлтый', '#FFCC00', 'ffcc00' -> 'FFCC00'."""
    value = raw.strip().lower()
    if value in NAMED_COLORS:
        return NAMED_COLORS[value]
    value = value.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{6}", value):
        return value.upper()
    raise ValueError(
        f"непонятный цвет {raw!r}: yellow, white, cyan, green или #RRGGBB"
    )


def parse_size(raw: str | int) -> int:
    value = str(raw).strip().lower()
    if value in NAMED_SIZES:
        return NAMED_SIZES[value]
    if value.isdigit() and 10 <= int(value) <= 200:
        return int(value)
    raise ValueError(
        f"непонятный размер {raw!r}: small, medium, large или число 10–200"
    )


@dataclass(frozen=True, slots=True)
class SubtitleStyle:
    """Как выглядят прожжённые текстовые субтитры.

    Применяется только к текстовым (SRT, ASS): графические PGS/VobSub —
    это картинки, их цвет и шрифт поменять нельзя.
    """

    color: str = "FFFF00"  # RRGGBB
    font: str = ""  # пусто — шрифт не менять
    size: int = 48  # пикселей на кадр 720 строк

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
        """ASS хранит цвет как &HAABBGGRR."""
        rr, gg, bb = self.color[0:2], self.color[2:4], self.color[4:6]
        return f"&H00{bb}{gg}{rr}"


def restyle_ass(text: str, style: SubtitleStyle, plain: bool) -> str:
    """Перекрашивает стили ASS-файла.

    plain=True — субтитры пришли из SRT и у них один стиль по умолчанию:
    ставим цвет, шрифт, размер и чёрную обводку для читаемости.
    plain=False — настоящий ASS с оформлением: меняем только цвет и шрифт,
    размеры и положение надписей оставляем как задумал автор.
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
    """Какие дорожки брать. Пустой список языков означает «все»."""

    audio_languages: tuple[str, ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    subtitles: SubtitleMode = SubtitleMode.SOFT
    drop_commentary: bool = True
    external_subtitles: bool = True
    #: Сколько звуковых дорожек оставить, 0 — без ограничения.
    audio_limit: int = 0
    #: Конкретные дорожки; если заданы, языки служат только запасным путём.
    audio_picks: tuple[TrackPick, ...] = ()
    subtitle_picks: tuple[TrackPick, ...] = ()
    #: Оформление прожига; None — как в самих субтитрах.
    style: SubtitleStyle | None = None

    def describe(self) -> str:
        if self.audio_picks:
            audio = "; ".join(p.describe() for p in self.audio_picks)
        else:
            audio = ", ".join(self.audio_languages) or "все"
        if self.audio_limit:
            audio += f", не больше {self.audio_limit}"
        subs = self.subtitles.title
        if self.subtitles in (SubtitleMode.SOFT, SubtitleMode.BURN):
            if self.subtitle_picks:
                picks = "; ".join(p.describe() for p in self.subtitle_picks)
                subs += f" ({picks})"
            else:
                subs += f" ({', '.join(self.subtitle_languages) or 'любой язык'})"
            if self.subtitles is SubtitleMode.BURN and self.style:
                subs += f", стиль: {self.style.describe()}"
        text = f"звук: {audio}; субтитры: {subs}"
        if not self.drop_commentary:
            text += "; с комментариями"
        return text


@dataclass(slots=True)
class TrackSelection:
    """Итог выбора для одного файла."""

    audio: list[Stream] = field(default_factory=list)
    subtitles: list[Stream] = field(default_factory=list)
    external: list[ExternalSubtitle] = field(default_factory=list)
    mode: SubtitleMode = SubtitleMode.SOFT
    #: Что пошло не так, как просили. Показывается в --dry-run и пишется в лог.
    notes: list[str] = field(default_factory=list)
    #: ffprobe недоступен — выбор не делался, движок решает сам.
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
            return ["дорожки не определены (нет ffprobe): движок выберет сам"]
        lines: list[str] = []
        if self.audio:
            lines.append("звук: " + "; ".join(
                f"#{s.handbrake_number} {s.describe()}" for s in self.audio
            ))
        else:
            lines.append("звук: нет")
        if self.mode is SubtitleMode.NONE:
            lines.append("субтитры: нет")
        elif self.mode is SubtitleMode.FORCED:
            lines.append("субтитры: прожиг forced-надписей (поиск HandBrake)")
        elif self.mode is SubtitleMode.BURN:
            chosen = self.burned
            if chosen is None:
                lines.append("субтитры: прожигать нечего")
            elif isinstance(chosen, ExternalSubtitle):
                lines.append(f"прожиг: файл {chosen.describe()}")
            else:
                lines.append(f"прожиг: #{chosen.handbrake_number} {chosen.describe()}")
        else:
            items = [f"#{s.handbrake_number} {s.describe()}" for s in self.subtitles]
            items += [f"файл {e.describe()}" for e in self.external]
            lines.append("субтитры: " + ("; ".join(items) if items else "нет"))
        lines.extend(f"! {note}" for note in self.notes)
        return lines


def _by_language(
    items: list, languages: tuple[str, ...]
) -> tuple[list, list[str]]:
    """Оставляет подходящие по языку, в порядке предпочтения языков."""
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

    # ---- звук ---------------------------------------------------------
    picked_audio: list[Stream] = []
    for pick in policy.audio_picks:
        stream = pick.match(source.audio)
        if stream is None:
            selection.notes.append(f"нет звуковой дорожки {pick.describe()}")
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
            f"нет звука на {', '.join(policy.audio_languages)}, "
            f"взята дорожка #{fallback.handbrake_number} ({fallback.language})"
        )
    elif missing and audio:
        selection.notes.append(f"нет звука на {', '.join(missing)}")
    if picked_audio:
        audio = picked_audio
    elif policy.audio_picks:
        selection.notes.append("выбранного звука нет — взят по языкам")
    if policy.audio_limit and len(audio) > policy.audio_limit:
        if not policy.audio_languages:
            # Без предпочтений по языку первой ставим дорожку по умолчанию.
            audio.sort(key=lambda s: not s.default)
        audio = audio[: policy.audio_limit]
    selection.audio = audio

    # ---- субтитры -----------------------------------------------------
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
                selection.notes.append(f"нет субтитров {pick.describe()}")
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
            selection.notes.append("выбранных субтитров нет — подбор по языку")
        else:
            if container == "mp4":
                bitmap = [s for s in internal_picked if s.is_bitmap]
                if bitmap:
                    selection.notes.append(
                        "графические субтитры не помещаются в MP4 и пропущены"
                    )
                internal_picked = [s for s in internal_picked if not s.is_bitmap]
            selection.subtitles = internal_picked
            selection.external = external_picked
            return selection

    internal, _ = _by_language(list(source.subtitles), policy.subtitle_languages)
    outside, _ = _by_language(external, policy.subtitle_languages)
    if policy.subtitle_languages:
        # Внешний файл без языка в имени считаем подходящим: его положили
        # рядом с фильмом специально.
        outside += [e for e in external if e.language == UNDEFINED]

    if mode is SubtitleMode.SOFT:
        if container == "mp4":
            bitmap = [s for s in internal if s.is_bitmap]
            if bitmap:
                selection.notes.append(
                    f"{len(bitmap)} дорожк(и) PGS/VobSub не помещаются в MP4 "
                    "и пропущены: прожгите их (--subs burn) или выберите MKV"
                )
            internal = [s for s in internal if not s.is_bitmap]
        selection.subtitles = internal
        selection.external = outside
        if policy.subtitle_languages and not internal and not outside:
            selection.notes.append(
                f"нет субтитров на {', '.join(policy.subtitle_languages)}"
            )
        return selection

    # BURN: одна дорожка. Полная важнее forced, внешний файл важнее
    # встроенного — его кладут рядом именно для этого фильма.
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
        wanted = ", ".join(policy.subtitle_languages) or "любом языке"
        selection.notes.append(f"нет субтитров на {wanted} — прожигать нечего")
    return selection


# ----------------------------------------------------- аргументы движков

#: Плейсхолдеры, которые разворачиваются в несколько аргументов.
SPLICE_PLACEHOLDERS = frozenset({"{audio}", "{subtitles}", "{maps}"})


def _safe_link(
    target: Path, linkdir: Path, name: str, allow_copy: bool = True
) -> Path | None:
    """Ссылка на файл с безопасным именем.

    HandBrake делит --srt-file по запятым, а фильтр subtitles у ffmpeg
    спотыкается о двоеточия и кавычки. Ссылка из временной папки
    снимает обе проблемы, не трогая файлы пользователя.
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
        # Без ffprobe ведём себя как раньше: все дорожки подряд.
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


def _filter_escape(path: str) -> str:
    """Экранирование значения для фильтра ffmpeg (два уровня)."""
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
) -> tuple[dict[str, list[str]], str]:
    """Возвращает развороты для {maps} и строку для {burn}."""
    if selection.unknown:
        # Без ffprobe карты не задаём: ffmpeg выберет поток сам.
        return {"{maps}": []}, ""

    maps = ["-map", "0:V:0"]
    for stream in selection.audio:
        maps += ["-map", f"0:a:{stream.position}"]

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
                f"ffmpeg: {dropped} дорожк(и) субтитров нельзя положить в {container}"
            )
        for stream in usable:
            maps += ["-map", f"0:s:{stream.position}"]
        if usable:
            maps += ["-c:s", "mov_text" if container == "mp4" else "copy"]
        if selection.external:
            selection.notes.append(
                "ffmpeg-пресет не вкладывает внешние .srt/.ass дорожкой "
                "(прожечь можно: --subs burn)"
            )
    elif mode is SubtitleMode.FORCED:
        selection.notes.append(
            "ffmpeg не умеет искать forced-надписи — субтитры не переносятся"
        )
    elif mode is SubtitleMode.BURN:
        chosen = selection.burned
        if isinstance(chosen, ExternalSubtitle):
            link = _safe_link(chosen.path, linkdir, "burn")
            burn = f",subtitles=filename={_filter_escape(str(link))}"
        elif chosen is not None:
            if chosen.is_bitmap:
                selection.notes.append(
                    "ffmpeg-пресет не прожигает PGS/VobSub — используйте "
                    "HandBrake-пресет"
                )
            else:
                # Видео не копируем: без ссылки берём настоящий путь.
                link = _safe_link(source, linkdir, "source", allow_copy=False)
                burn = (
                    f",subtitles=filename={_filter_escape(str(link or source))}"
                    f":si={chosen.position}"
                )
    return {"{maps}": maps}, burn

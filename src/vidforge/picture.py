"""What the source picture needs before encoding: HDR and interlacing.

An ordinary SDR progressive movie needs nothing, and then every placeholder
from here expands to nothing: the command is exactly the one in the preset.
Only a file that would otherwise come out broken gets extra filters:

* HDR shown as SDR looks grey and washed out, so it is tone mapped
  (unless the preset keeps HDR);
* interlaced DVD and TV recordings show combing on motion, so they are
  deinterlaced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction

#: PQ (HDR10, HDR10+, most Dolby Vision) and HLG (broadcast HDR).
HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
#: ffprobe field_order values of interlaced video.
INTERLACED_ORDERS = frozenset({"tt", "bb", "tb", "bt"})
#: These codecs are practically never interlaced: not worth a test decode.
_PROGRESSIVE_CODECS = frozenset({"hevc", "av1", "vp8", "vp9"})
#: Share of combed frames in the test decode that means "interlaced".
#: Film with 3:2 pulldown has about 40 %, noise on a clean film about 0 %.
COMBED_SHARE = 0.3


class HdrPolicy(str, Enum):
    #: HDR sources become SDR and look right on any screen.
    SDR = "sdr"
    #: HDR stays HDR: for an HDR TV and for archiving.
    KEEP = "keep"


@dataclass(frozen=True, slots=True)
class Picture:
    """The video stream of a source according to ffprobe."""

    codec: str = ""
    width: int = 0
    height: int = 0
    field_order: str = ""
    transfer: str = ""
    primaries: str = ""
    matrix: str = ""
    #: Video bitrate in bits per second, when the container knows it.
    bitrate: int | None = None
    dolby_vision_profile: int | None = None
    #: x265 options with the HDR10 metadata: "master-display=...:max-cll=...".
    hdr10: str = ""
    #: Combing found by a test decode of a file with no interlacing flag:
    #: "tff", "bff" or empty.
    combed: str = ""

    @property
    def is_hdr(self) -> bool:
        return self.transfer in HDR_TRANSFERS

    @property
    def is_interlaced(self) -> bool:
        return self.field_order in INTERLACED_ORDERS or bool(self.combed)

    @property
    def needs_comb_test(self) -> bool:
        """No interlacing flag at all, typical for AVI: look at the frames."""
        return (
            self.field_order in ("", "unknown")
            and self.codec not in _PROGRESSIVE_CODECS
            and 0 < self.height <= 1088
        )

    @property
    def wrong_colours(self) -> bool:
        """Dolby Vision profile 5 has no ordinary picture inside.

        Decoded without Dolby Vision processing it is green and purple.
        """
        return self.dolby_vision_profile == 5


@dataclass(slots=True)
class PictureFix:
    """Expansions for {filters}, {deinterlace}, {tonemap} and {hdr_metadata}."""

    filters: list[str] = field(default_factory=list)
    #: Goes before the first -vf filter, hence the comma at the end.
    deinterlace: str = ""
    #: Goes after scaling (4K floats are slow), hence the leading comma.
    tonemap: str = ""
    hdr10: str = ""
    notes: list[str] = field(default_factory=list)


def picture_from_ffprobe(stream: dict, frame: dict | None = None) -> Picture:
    """Parses a stream from `ffprobe -show_streams` and its first frame."""
    tags = {str(k).lower(): v for k, v in (stream.get("tags") or {}).items()}
    side_data = list(stream.get("side_data_list") or [])
    frame_data = list((frame or {}).get("side_data_list") or [])
    profile = next(
        (
            _integer(item.get("dv_profile"))
            for item in side_data
            if "dv_profile" in item
        ),
        None,
    )

    def known(name: str) -> str:
        value = str(stream.get(name) or "")
        return "" if value in ("unknown", "unspecified") else value

    return Picture(
        codec=str(stream.get("codec_name") or ""),
        width=_integer(stream.get("width")) or 0,
        height=_integer(stream.get("height")) or 0,
        field_order=known("field_order"),
        transfer=known("color_transfer"),
        primaries=known("color_primaries"),
        matrix=known("color_space"),
        bitrate=_integer(stream.get("bit_rate"))
        or _integer(tags.get("bps") or tags.get("bps-eng")),
        dolby_vision_profile=profile,
        # The bitstream (frame) is the primary source, the container a backup.
        hdr10=_hdr10_params(frame_data) or _hdr10_params(side_data),
    )


def _integer(raw) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _hdr10_params(side_data: list[dict]) -> str:
    """HDR10 static metadata in the x265 syntax."""
    params: list[str] = []
    for item in side_data:
        kind = str(item.get("side_data_type") or "").lower()
        try:
            if "mastering display" in kind:
                def chroma(key: str, source=item) -> int:
                    return round(Fraction(source[key]) * 50000)

                def light(key: str, source=item) -> int:
                    return round(Fraction(source[key]) * 10000)

                display = "".join(
                    f"{letter}({chroma(f'{name}_x')},{chroma(f'{name}_y')})"
                    for letter, name in (
                        ("G", "green"), ("B", "blue"), ("R", "red"),
                        ("WP", "white_point"),
                    )
                )
                display += f"L({light('max_luminance')},{light('min_luminance')})"
                params.append(f"master-display={display}")
            elif "content light" in kind:
                params.append(
                    f"max-cll={int(item['max_content'])},{int(item['max_average'])}"
                )
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    return ":".join(params)


#: mobius keeps the brightness of ordinary scenes and only rolls off the
#: highlights; hable makes the whole movie noticeably darker.
_TONEMAP = "mobius"


def handbrake_fix(picture: Picture | None, policy: HdrPolicy) -> PictureFix:
    fix = PictureFix()
    if picture is None:
        return fix
    if picture.is_interlaced:
        # comb-detect makes decomb touch only the frames that need it.
        fix.filters += ["--comb-detect", "--decomb"]
        fix.notes.append("picture: interlaced source, deinterlacing")
    if picture.is_hdr and policy is HdrPolicy.SDR:
        fix.filters += [
            "--colorspace",
            "primaries=bt709:transfer=bt709:matrix=bt709:range=tv:"
            f"tonemap={_TONEMAP}:desat=0",
        ]
    _note_hdr(fix, picture, policy)
    return fix


def ffmpeg_fix(picture: Picture | None, policy: HdrPolicy) -> PictureFix:
    fix = PictureFix()
    if picture is None:
        return fix
    if picture.is_interlaced:
        # A flagged source is trusted frame by frame. Without the flags every
        # frame has to be processed.
        deint = "interlaced" if not picture.combed else "all"
        parity = picture.combed or "auto"
        fix.deinterlace = f"bwdif=mode=send_frame:parity={parity}:deint={deint},"
        fix.notes.append("picture: interlaced source, deinterlacing")
    if picture.is_hdr and policy is HdrPolicy.SDR:
        # zscale refuses to guess missing colour tags, so fill them in.
        source = f"tin={picture.transfer}"
        if not picture.primaries:
            source += ":pin=bt2020"
        if not picture.matrix:
            source += ":min=bt2020nc"
        fix.tonemap = (
            f",zscale={source}:t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            f"tonemap={_TONEMAP}:desat=0,"
            "zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
        )
    if picture.transfer == "smpte2084" and policy is HdrPolicy.KEEP and picture.hdr10:
        fix.hdr10 = f":hdr10=1:repeat-headers=1:{picture.hdr10}"
    chain = fix.deinterlace.rstrip(",") + fix.tonemap
    if chain:
        fix.filters = ["-vf", chain.lstrip(",")]
    _note_hdr(fix, picture, policy)
    return fix


def _note_hdr(fix: PictureFix, picture: Picture, policy: HdrPolicy) -> None:
    if picture.is_hdr:
        fix.notes.append(
            "picture: HDR source, converting to SDR"
            if policy is HdrPolicy.SDR
            else "picture: HDR source, HDR is kept"
        )
    if picture.wrong_colours:
        fix.notes.append(
            "! Dolby Vision profile 5: the colours of the result will be wrong"
        )

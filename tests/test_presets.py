"""Тесты системы пресетов и ограничений ночного режима."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

from vidforge.limits import (
    LimitGate,
    WorkLimit,
    parse_clock,
    parse_duration,
    resolve_deadline,
)
from vidforge.presets.model import (
    Engine,
    PresetError,
    Substitutions,
    expand,
)
from vidforge.presets.registry import BUILTIN_DIR, load_registry, parse_preset

MINIMAL = {
    "id": "test",
    "name": "Тест",
    "engine": "ffmpeg",
    "pass": [{"args": ["-i", "{input}", "{output}"]}],
}


# ----------------------------------------------------------------- пресеты


def test_builtin_presets_are_valid() -> None:
    registry = load_registry([BUILTIN_DIR])
    assert registry.errors == []
    assert "vhs-320p" in registry.ids


def test_vhs_preset_matches_original_script() -> None:
    """Параметры кодека должны совпадать с исходным ffmpeg-скриптом."""
    preset = load_registry([BUILTIN_DIR]).get("vhs-320p")
    assert preset is not None
    assert preset.engine is Engine.FFMPEG
    assert len(preset.passes) == 2
    assert preset.passes[0].analysis and not preset.passes[1].analysis

    first, second = (list(spec.args) for spec in preset.passes)
    for args in (first, second):
        # {burn} пуст, пока субтитры не прожигаются.
        assert args[args.index("-vf") + 1] == "scale=320:-2,hqdn3d{burn}"
        assert args[args.index("-c:v") + 1] == "libx265"
        assert args[args.index("-b:v") + 1] == "80k"
        assert args[args.index("-preset") + 1] == "slower"

    assert any(a.startswith("pass=1:stats={passlog}") for a in first)
    assert "-an" in first
    assert any(a.startswith("pass=2:stats={passlog}") for a in second)
    assert second[second.index("-b:a") + 1] == "32k"
    assert second[second.index("-ac") + 1] == "1"
    assert second[second.index("-ar") + 1] == "24000"
    assert second[second.index("-movflags") + 1] == "+faststart"


def test_expand_substitutes_paths_without_escaping(tmp_path: Path) -> None:
    values = Substitutions(
        input=Path("/кино/Мой фильм (2019).mkv"),
        output=tmp_path / "out.mp4",
        passlog=tmp_path / "stats",
        workdir=tmp_path,
        threads=6,
    )
    args = expand(("-i", "{input}", "-x", "pools={threads}", "{output}"), values)
    assert args[1] == "/кино/Мой фильм (2019).mkv"
    assert args[3] == "pools=6"
    assert args[4] == str(tmp_path / "out.mp4")


def test_unknown_placeholder_is_rejected() -> None:
    data = MINIMAL | {"pass": [{"args": ["-i", "{inpt}", "{output}"]}]}
    with pytest.raises(PresetError, match="неизвестная подстановка"):
        parse_preset(data, "тест")


def test_pass_without_output_is_rejected() -> None:
    data = MINIMAL | {"pass": [{"args": ["-i", "{input}"]}]}
    with pytest.raises(PresetError, match="output"):
        parse_preset(data, "тест")


def test_analysis_pass_may_not_write_output() -> None:
    data = MINIMAL | {
        "pass": [
            {"args": ["-i", "{input}", "{output}"], "analysis": True},
            {"args": ["-i", "{input}", "{output}"]},
        ]
    }
    with pytest.raises(PresetError, match="analysis"):
        parse_preset(data, "тест")


def test_last_pass_may_not_be_analysis() -> None:
    data = MINIMAL | {
        "pass": [{"args": ["-i", "{input}", "-f", "null"], "analysis": True}]
    }
    with pytest.raises(PresetError):
        parse_preset(data, "тест")


def test_unknown_engine_is_rejected() -> None:
    with pytest.raises(PresetError, match="движок"):
        parse_preset(MINIMAL | {"engine": "vlc"}, "тест")


def test_user_preset_overrides_builtin(tmp_path: Path) -> None:
    custom = tmp_path / "vhs.toml"
    custom.write_text(
        'id = "vhs-320p"\n'
        'name = "Мой VHS"\n'
        'engine = "ffmpeg"\n'
        '[[pass]]\n'
        'args = ["-i", "{input}", "{output}"]\n',
        encoding="utf-8",
    )
    registry = load_registry([BUILTIN_DIR, tmp_path])
    preset = registry.get("vhs-320p")
    assert preset is not None and preset.name == "Мой VHS"


def test_broken_preset_does_not_break_the_rest(tmp_path: Path) -> None:
    (tmp_path / "broken.toml").write_text("это не toml = = =", encoding="utf-8")
    registry = load_registry([BUILTIN_DIR, tmp_path])
    assert len(registry.errors) == 1
    assert "vhs-320p" in registry.ids


def test_output_name_depends_on_container() -> None:
    preset = parse_preset(
        MINIMAL | {"suffix": "VHS320", "container": "mkv"}, "тест"
    )
    assert preset.output_name("Фильм", with_suffix=True) == "Фильм_VHS320.mkv"
    assert preset.output_name("Фильм", with_suffix=False) == "Фильм.mkv"


# ------------------------------------------------------------------ лимиты


@pytest.mark.parametrize(
    "text,expected",
    [
        ("6h", timedelta(hours=6)),
        ("6h30m", timedelta(hours=6, minutes=30)),
        ("90m", timedelta(minutes=90)),
        ("2:30", timedelta(hours=2, minutes=30)),
        ("3ч", timedelta(hours=3)),
        ("45мин", timedelta(minutes=45)),
        ("2h30", timedelta(hours=2, minutes=30)),
        ("1.5h", timedelta(hours=1, minutes=30)),
        ("6", timedelta(hours=6)),
        ("2ч 15м", timedelta(hours=2, minutes=15)),
    ],
)
def test_parse_duration(text: str, expected: timedelta) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "30 15", "abc", "5d", "2h-30m"])
def test_parse_duration_rejects_nonsense(text: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(text)


def test_parse_clock_rejects_nonsense() -> None:
    assert parse_clock("07:00") == time(7, 0)
    with pytest.raises(ValueError):
        parse_clock("25:00")


def test_deadline_at_night_points_to_next_morning() -> None:
    now = datetime(2026, 7, 25, 23, 0)
    assert resolve_deadline(now, time(7, 0)) == datetime(2026, 7, 26, 7, 0)


def test_deadline_after_midnight_points_to_same_day() -> None:
    now = datetime(2026, 7, 26, 1, 0)
    assert resolve_deadline(now, time(7, 0)) == datetime(2026, 7, 26, 7, 0)


def test_batches_translate_to_file_cap() -> None:
    limit = WorkLimit(batches=2)
    assert limit.file_cap(jobs=5) == 10
    assert not limit.unlimited


def test_gate_stops_after_file_cap() -> None:
    gate = LimitGate(WorkLimit(files=3), jobs=2)
    assert [gate.take()[0] for _ in range(5)] == [True, True, True, False, False]
    assert gate.started == 3


def test_gate_takes_the_stricter_of_two_caps() -> None:
    gate = LimitGate(WorkLimit(files=3, batches=5), jobs=2)
    assert sum(gate.take()[0] for _ in range(20)) == 3


def test_gate_stops_at_deadline() -> None:
    moment = datetime(2026, 7, 25, 23, 0)

    def clock() -> datetime:
        return moment

    gate = LimitGate(WorkLimit(duration=timedelta(hours=1)), jobs=2, clock=clock)
    assert gate.take()[0] is True

    moment = datetime(2026, 7, 26, 0, 30)
    allowed, reason = gate.take()
    assert allowed is False and "время" in reason


def test_unlimited_gate_never_stops() -> None:
    gate = LimitGate(WorkLimit(), jobs=4)
    assert all(gate.take()[0] for _ in range(200))


# ------------------------------------------------------- ночной режим (меню)


def test_every_ready_option_is_meaningful() -> None:
    """Каждый готовый вариант, кроме первого, обязан что-то ограничивать."""
    from vidforge.nightmode import LIMIT_OPTIONS

    assert LIMIT_OPTIONS[0].key == "all"
    assert LIMIT_OPTIONS[0].limit is not None
    assert LIMIT_OPTIONS[0].limit.unlimited

    middle = [o for o in LIMIT_OPTIONS[1:] if not o.manual]
    assert len(middle) >= 3
    for option in middle:
        assert option.limit is not None
        assert not option.limit.unlimited, f"{option.key} ничего не ограничивает"


def test_manual_option_is_last_and_has_no_limit() -> None:
    from vidforge.nightmode import LIMIT_OPTIONS

    last = LIMIT_OPTIONS[-1]
    assert last.manual and last.limit is None
    assert sum(1 for o in LIMIT_OPTIONS if o.manual) == 1


def test_option_keys_are_unique() -> None:
    from vidforge.nightmode import LIMIT_OPTIONS

    keys = [o.key for o in LIMIT_OPTIONS]
    assert len(keys) == len(set(keys))


def test_option_by_key_round_trip() -> None:
    from vidforge.nightmode import LIMIT_OPTIONS, option_by_key

    for option in LIMIT_OPTIONS:
        assert option_by_key(option.key) is option
    with pytest.raises(KeyError):
        option_by_key("нет такого")


def test_compose_takes_only_checked_kinds() -> None:
    """Введённое значение не должно попасть в лимит, если пункт не отмечен."""
    from vidforge.nightmode import compose_limit

    limit = compose_limit(["files"], batches=9, files=3, until=time(7, 0))
    assert limit.files == 3
    assert limit.batches is None and limit.until is None


def test_compose_with_nothing_checked_is_unlimited() -> None:
    from vidforge.nightmode import compose_limit

    assert compose_limit([], files=10, batches=2).unlimited


def test_compose_combines_several_kinds() -> None:
    from vidforge.nightmode import compose_limit

    limit = compose_limit(
        ["batches", "until"], batches=2, until=time(7, 0), files=99
    )
    assert limit.batches == 2 and limit.until == time(7, 0)
    assert limit.files is None
    assert limit.file_cap(jobs=5) == 10


def test_ready_options_describe_themselves() -> None:
    from vidforge.nightmode import LIMIT_OPTIONS

    for option in LIMIT_OPTIONS:
        assert option.label.strip()
        assert option.hint.strip()
        if option.limit is not None and not option.limit.unlimited:
            assert option.limit.describe(jobs=4) != "без ограничений"


# ------------------------------------------------- целостность набора


def test_suffixes_are_unique() -> None:
    """Одинаковый суффикс означал бы, что два профиля пишут в одну папку."""
    from vidforge.presets.registry import BUILTIN_DIR, load_registry

    presets = load_registry([BUILTIN_DIR]).presets
    suffixes = [p.suffix for p in presets]
    duplicates = {s for s in suffixes if suffixes.count(s) > 1}
    assert not duplicates, f"повторяются суффиксы: {duplicates}"


def test_every_preset_has_suffix_and_description() -> None:
    from vidforge.presets.registry import BUILTIN_DIR, load_registry

    for preset in load_registry([BUILTIN_DIR]).presets:
        assert preset.suffix, f"{preset.id}: пустой суффикс"
        assert len(preset.description) > 20, f"{preset.id}: нет описания"
        assert preset.memory_per_job_mb >= 400, f"{preset.id}: подозрительно мало"


def test_orders_do_not_collide() -> None:
    from vidforge.presets.registry import BUILTIN_DIR, load_registry

    orders = [p.order for p in load_registry([BUILTIN_DIR]).presets]
    assert len(orders) == len(set(orders)), "порядок в меню неоднозначен"


def test_set_covers_the_main_cases() -> None:
    from vidforge.presets.registry import BUILTIN_DIR, load_registry

    ids = load_registry([BUILTIN_DIR]).ids
    assert "vhs-320p" in ids                  # предельное сжатие
    assert "firehd8-anim-h265" in ids         # проверенный профиль планшета
    assert any(i.startswith("tv-") for i in ids)
    assert any("burn" in i for i in ids)      # прожиг субтитров
    assert len(ids) >= 12


# ------------------------------------------------ загрузка процессора


def test_cpu_meter_reads_the_system() -> None:
    from vidforge.cpustat import CpuMeter

    meter = CpuMeter()
    if not meter.available:  # не Linux — метрика просто отсутствует
        assert not meter.snapshot().known
        return
    # Занимаем процессор, чтобы замер был отличен от нуля.
    total = 0
    for index in range(2_000_000):
        total += index
    value = meter.sample()
    assert 0.0 <= value <= 100.0
    snapshot = meter.snapshot()
    assert snapshot.known and 0.0 <= snapshot.average <= 100.0


def test_cpu_meter_survives_missing_proc(monkeypatch=None) -> None:
    from unittest import mock

    from vidforge import cpustat

    with mock.patch.object(cpustat, "_read_totals", return_value=None):
        meter = cpustat.CpuMeter()
        assert not meter.available
        assert meter.sample() == 0.0
        assert not meter.snapshot().known


@pytest.mark.parametrize(
    "average,jobs,expected",
    [
        (45.0, 5, 10),    # ровно случай пользователя: половина простаивает
        (43.0, 5, 10),
        (90.0, 5, None),  # уже под завязку — совет не нужен
        (82.0, 5, None),  # в пределах допуска
        (25.0, 2, 7),
        (0.0, 5, None),   # нет данных
    ],
)
def test_suggest_jobs(average: float, jobs: int, expected) -> None:
    from vidforge.cpustat import suggest_jobs

    assert suggest_jobs(average, jobs, cores=20, memory_cap=20) == expected


def test_suggest_jobs_respects_memory_and_cores() -> None:
    from vidforge.cpustat import suggest_jobs

    # Хотелось бы 10, но памяти хватает на 6.
    assert suggest_jobs(45.0, 5, cores=20, memory_cap=6) == 6
    # Хотелось бы 10, но ядер всего 8.
    assert suggest_jobs(45.0, 5, cores=8, memory_cap=20) == 8
    # Упёрлись во всё сразу — совета нет.
    assert suggest_jobs(45.0, 5, cores=5, memory_cap=5) is None


def test_low_res_presets_declare_small_cpu_appetite() -> None:
    """Мелкое разрешение не должно резервировать по четыре ядра."""
    from vidforge.presets.registry import BUILTIN_DIR, load_registry

    registry = load_registry([BUILTIN_DIR])
    assert registry.get("vhs-320p").cpu_per_job <= 2
    assert registry.get("pocket-480p").cpu_per_job <= 2
    # Профили планшета и ТВ остаются как были.
    assert registry.get("firehd8-anim-h265").cpu_per_job == 4
    assert registry.get("tv-film-h265").cpu_per_job == 4


def test_planner_scales_jobs_with_cpu_appetite() -> None:
    from vidforge.planner import cpu_count, plan_parallelism

    small = plan_parallelism(memory_per_job_mb=700, cpu_per_job=2)
    large = plan_parallelism(memory_per_job_mb=700, cpu_per_job=4)
    if cpu_count() >= 4:
        assert small.jobs >= large.jobs
    assert small.limited_by in {"числом ядер", "объёмом памяти", "числом файлов"}

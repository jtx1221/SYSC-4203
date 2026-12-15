from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from wxbot.metar import day_observations, local_day_bounds, parse_metar_line, parse_metar_text

NOW = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)


def test_tgroup_preferred_over_body():
    ob = parse_metar_line("METAR KLGA 151851Z 17005KT 7SM SCT005 BKN015 OVC029 16/16 A2953 RMK AO2 SLP000 T01610156", NOW)
    assert ob.station == "KLGA" and ob.routine and ob.tenths == 161 and ob.has_tgroup
    assert ob.time == datetime(2026, 12, 15, 18, 51, tzinfo=UTC)


def test_negative_tgroup():
    ob = parse_metar_line("METAR CYYZ 151800Z 27010KT 15SM FEW040 M02/M08 A3012 RMK SC1 T10171022", NOW)
    assert ob.tenths == -17


def test_body_temperature_when_no_tgroup():
    ob = parse_metar_line("METAR EGLC 151920Z AUTO 21010KT 170V240 9999 BKN014 12/10 Q1020", NOW)
    assert ob.tenths == 120 and not ob.has_tgroup
    ob = parse_metar_line("METAR UUWW 151900Z 00000MPS CAVOK M11/M17 Q1030 R06/190060 NOSIG", NOW)
    assert ob.tenths == -110


def test_speci_is_not_routine_and_unlabeled_is_routine():
    sp = parse_metar_line("SPECI KLGA 151853Z COR 17005KT 6SM BKN005 16/16 A2952 RMK AO2 T01610156", NOW)
    assert not sp.routine and sp.corrected
    un = parse_metar_line("KLGA 151951Z 17005KT 7SM OVC029 16/16 A2953 RMK AO2 T01560150", NOW)
    assert un.routine and un.tenths == 156


def test_visibility_fraction_not_mistaken_for_temperature():
    ob = parse_metar_line("METAR KSEA 151853Z 18012KT 1 1/2SM -RA BR OVC008 09/08 A2990 RMK AO2", NOW)
    assert ob.tenths == 90


def test_missing_temperature():
    ob = parse_metar_line("METAR XXXX 151900Z NIL", NOW)
    assert ob is not None and ob.tenths is None


def test_tgroup_must_be_exactly_eight_digits():
    ob = parse_metar_line("METAR KLGA 151851Z 17005KT 10SM 16/16 A2953 RMK AO2 T016101560", NOW)
    assert ob.tenths == 160 and not ob.has_tgroup


def test_day_rollover_to_previous_month():
    ob = parse_metar_line("METAR KLGA 302351Z 17005KT 10SM 16/16 A2953 RMK T01610156", datetime(2026, 12, 1, 1, 0, tzinfo=UTC))
    assert ob.time == datetime(2026, 11, 30, 23, 51, tzinfo=UTC)


def test_local_day_bounds_dst():
    ny = ZoneInfo("America/New_York")
    s, e = local_day_bounds(date(2026, 3, 8), ny)  # spring forward: 23h day
    assert (e - s).total_seconds() == 23 * 3600
    s, e = local_day_bounds(date(2026, 11, 1), ny)  # fall back: 25h day
    assert (e - s).total_seconds() == 25 * 3600


def test_day_observations_filters_local_day_and_speci():
    ny = ZoneInfo("America/New_York")
    text = "\n".join([
        "METAR KLGA 160451Z 17005KT 10SM 20/16 A2953 RMK T02000156",   # 23:51 local Dec 15 -> counts
        "METAR KLGA 160551Z 17005KT 10SM 25/16 A2953 RMK T02500156",   # 00:51 local Dec 16 -> excluded
        "SPECI KLGA 151953Z 17005KT 10SM 22/16 A2953 RMK T02200156",   # SPECI -> excluded
        "METAR KLGA 151951Z 17005KT 10SM 18/16 A2953 RMK T01830156",
        "METAR KLGA 150451Z 17005KT 10SM 30/16 A2953 RMK T03000156",   # 23:51 local Dec 14 -> excluded
    ])
    obs = parse_metar_text(text, datetime(2026, 12, 16, 7, 0, tzinfo=UTC))
    hi = day_observations(obs, date(2026, 12, 15), ny, "high")
    assert hi.extreme == 200 and len(hi.readings) == 2 and not hi.conflict
    lo = day_observations(obs, date(2026, 12, 15), ny, "low")
    assert lo.extreme == 183


def test_conflicting_duplicates_flagged():
    ny = ZoneInfo("America/New_York")
    text = "\n".join([
        "METAR KLGA 151951Z 17005KT 10SM 18/16 A2953 RMK T01830156",
        "METAR KLGA 151951Z COR 17005KT 10SM 19/16 A2953 RMK T01890156",
    ])
    obs = parse_metar_text(text, NOW)
    d = day_observations(obs, date(2026, 12, 15), ny, "high")
    assert d.conflict and d.extreme == 189


def test_outlier_flagged():
    ny = ZoneInfo("America/New_York")
    lines = [f"METAR KLGA 15{h:02d}51Z 17005KT 10SM 10/05 A2953 RMK T01000050" for h in range(12, 20)]
    lines.append("METAR KLGA 152051Z 17005KT 10SM 31/05 A2953 RMK T03100050")
    lines.append("METAR KLGA 152151Z 17005KT 10SM 10/05 A2953 RMK T01000050")
    lines.append("METAR KLGA 152251Z 17005KT 10SM 10/05 A2953 RMK T01000050")
    obs = parse_metar_text("\n".join(lines), datetime(2026, 12, 15, 23, 0, tzinfo=UTC))
    d = day_observations(obs, date(2026, 12, 15), ny, "high")
    assert d.outlier


def test_corrupted_report_flags_the_day():
    # Real KORD report from 2026-12-06: body 10C but T-group 20.0C (and altimeter A5959). Polymarket ignored it.
    ny = ZoneInfo("America/Chicago")
    text = "\n".join([
        "METAR KORD 061451Z 06010KT 3SM RA BR BKN005 OVC009 10/09 A2967 RMK AO2 SLP048 P0015 60027 T01000089 58039 $",
        "METAR KORD 061551Z 15011G20KT 2 1/2SM RA BR OVC006 10/09 A5959 RMK SLP021 P0015 T02000089",
        "METAR KORD 061651Z 02013KT 2SM RA BR OVC006 10/09 A2950 RMK AO2 SLP991 P0009 T01000089 $",
    ])
    obs = parse_metar_text(text, datetime(2026, 12, 7, 0, 0, tzinfo=UTC))
    assert obs[1].inconsistent and not obs[0].inconsistent
    d = day_observations(obs, date(2026, 12, 6), ny, "high")
    assert d.corrupt and d.suspect

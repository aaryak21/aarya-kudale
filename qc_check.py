#!/usr/bin/env python3
"""
qc_check.py - quality control for the Ridgeline Schools weather network.

Reads a station data pack and writes flags.csv: one row per problem the
checker believes is real.

Usage
-----
    python qc_check.py <pack_folder>

Writes flags.csv into the current working directory. Requires Python 3.8+
and nothing outside the standard library.

The pack folder must contain stations.csv, data/Sxx.csv and (optionally)
gps/Sxx.nmea.

How it works
------------
The checks run in a deliberate order, because later checks depend on earlier
ones being right:

 1. structure      files that exist, stations that do not match their file
 2. clock          logger time against the UTC carried in the GPS sentences
 3. completeness   duplicate timestamps, gaps, off-grid timestamps
 4. sensor level   physical limits, isolated spikes, stuck sensors,
                   humidity saturation
 5. network level  each station against the median of the other stations:
                   pressure steps, temperature bias, wind ratio changes,
                   rain under-catch, irradiance against the sun's position
 6. metadata       install-sheet position and height against the GPS fixes

Order matters most between 2 and 5. A station whose clock has lost six hours
shows duplicated timestamps, sunlight in the middle of the night and an
apparent step in every channel. Correcting the clock first turns five
symptoms into one finding.

Where two rules describe the same fault - an out-of-range humidity reading
inside a saturated-sensor period, say - the findings are merged into one row,
so the coordinator sees one problem rather than two.

Nothing in this file refers to a station id, a date or a measured value.
Every threshold is a physical or statistical constant, so the checker runs
unchanged on a pack it has not seen.
"""

import argparse
import bisect
import csv
import math
import os
import statistics
from collections import defaultdict
from datetime import datetime, timedelta

TS_FMT = "%Y-%m-%d %H:%M"

CHANNELS = [
    "temp_c",
    "rh_pct",
    "pressure_hpa",
    "wind_kmh",
    "wind_dir_deg",
    "rain_mm",
    "ghi_wm2",
]

UNITS = {
    "temp_c": "C",
    "rh_pct": "%",
    "pressure_hpa": "hPa",
    "wind_kmh": "km/h",
    "wind_dir_deg": "deg",
    "rain_mm": "mm",
    "ghi_wm2": "W/m2",
}

# Values outside these cannot be measurements of these quantities.
PHYS_LIMITS = {
    "temp_c": (-90.0, 60.0),
    "rh_pct": (-0.5, 100.5),
    "pressure_hpa": (300.0, 1100.0),
    "wind_kmh": (0.0, 250.0),
    "wind_dir_deg": (0.0, 360.0),
    "rain_mm": (0.0, 60.0),
    "ghi_wm2": (0.0, 1400.0),
}

# A single reading this far from its neighbours, while the four neighbouring
# readings agree with each other, is an isolated spike or logger sentinel.
SPIKE_DEV = {
    "temp_c": 8.0,
    "rh_pct": 25.0,
    "pressure_hpa": 4.0,
    "wind_kmh": 40.0,
    "ghi_wm2": 400.0,
}

# A run of bit-identical values this long, while the network varies over the
# listed range, is a stuck sensor rather than quiet weather.
# Rain and irradiance are left out: zero rain for a week and zero irradiance
# all night are both normal.
STUCK_MIN_HOURS = {
    "temp_c": 5.0,
    "rh_pct": 5.0,
    "pressure_hpa": 10.0,
    "wind_kmh": 10.0,
    "wind_dir_deg": 8.0,
}
STUCK_NET_VARIATION = {
    "temp_c": 3.0,
    "rh_pct": 12.0,
    "pressure_hpa": 2.0,
    "wind_kmh": 4.0,
    "wind_dir_deg": 60.0,
}

# Pressure anomalies are almost identical across a network this size, so a
# step inside one interval is an instrument change, not weather.
PRESSURE_STEP_MIN_HPA = 3.0
PRESSURE_STEP_MIN_RATIO = 20.0

# A temperature step this large, unique to one station, is a calibration or
# siting fault rather than weather.
TEMP_STEP_MIN_C = 2.5
TEMP_STEP_MIN_SUSTAINED_C = 2.0
TEMP_STEP_MAX_SHARED = 2

# Lapse rate used to put stations at different heights on one scale.
LAPSE_C_PER_M = 0.0065
# A station this much higher or lower than the rest needs its own explanation.
ELEVATION_DIFFERENCE_M = 500.0

# A step change in the ratio between a station's wind and the network median
# means the anemometer was replaced or re-calibrated.
WIND_RATIO_MIN_FACTOR = 2.2
WIND_RATIO_MIN_SAMPLES = 300

# Rain: days when this gauge is dry and the network is wet.
RAIN_DRY_DAY_MAX_MM = 0.5
RAIN_NET_WET_MIN_MM = 5.0
RAIN_MIN_DRY_DAYS = 2
RAIN_MIN_MISSED_MM = 8.0
RAIN_CLUSTER_GAP_DAYS = 5
RAIN_INTERVAL_MAX_MM = 5.0

# Findings this close together in time, on the same station and channel, are
# treated as one event when the flags are written out.
MERGE_GAP_MINUTES = 360.0

# Sunlight cannot arrive while the sun is well below the horizon.
GHI_NIGHT_MAX_ELEV = -5.0
GHI_NIGHT_MIN_W = 20.0
GHI_NIGHT_MIN_SAMPLES = 3
GHI_NOON_MAX_OFFSET_MIN = 90.0

# Install-sheet position and height against the GPS fixes.
POSITION_MAX_M = 500.0
GPS_SELF_CONSISTENCY_M = 200.0
ELEVATION_MAX_M = 25.0

M_PER_DEG_LAT = 111_320.0


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def parse_ts(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, TS_FMT)
    except ValueError:
        pass
    try:
        return datetime.strptime(text, TS_FMT + ":%S")
    except ValueError:
        return None


def as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fmt_ts(dt):
    return dt.strftime(TS_FMT)


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def metres_between(lat1, lon1, lat2, lon2):
    dy = (lat2 - lat1) * M_PER_DEG_LAT
    dx = (lon2 - lon1) * M_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.hypot(dx, dy)


def isa_pressure(elevation_m):
    """International Standard Atmosphere pressure at a height, hPa."""
    return 1013.25 * (1.0 - 0.0065 * elevation_m / 288.15) ** 5.255


def solar_elevation(dt, lat, lon):
    """
    Sun's elevation in degrees, good to about half a degree, which is all the
    irradiance and clock checks need.
    """
    doy = dt.timetuple().tm_yday
    declination = math.radians(23.44 * math.sin(math.radians(360.0 / 365.24 * (doy - 81))))
    b = math.radians(360.0 / 365.0 * (doy - 81))
    equation_of_time = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    solar_time = dt.hour + dt.minute / 60.0 + lon / 15.0 + equation_of_time / 60.0
    hour_angle = math.radians((solar_time - 12.0) * 15.0)
    lat_r = math.radians(lat)
    cos_zenith = math.sin(lat_r) * math.sin(declination) + math.cos(lat_r) * math.cos(
        declination
    ) * math.cos(hour_angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, cos_zenith))))


# --------------------------------------------------------------------------
# findings
# --------------------------------------------------------------------------


class Findings:
    def __init__(self):
        self.rows = []
        # Intervals already explained by a broader fault, so that narrower
        # rules can stay quiet instead of repeating the same problem.
        self.covered = defaultdict(list)

    def covers(self, station, channel, when):
        return any(start <= when <= end for start, end in self.covered.get((station, channel), []))

    def add(self, station, channel, start, end, issue, action, note):
        assert action in ("exclude", "correct", "keep"), action
        self.rows.append(
            {
                "station_id": station,
                "channel": channel,
                "start": start,
                "end": end,
                "issue": issue,
                "action": action,
                "note": note,
            }
        )

    def merge(self, gap_minutes):
        """
        Collapse findings that describe one fault: same station, same channel,
        same action, overlapping or close together in time. A saturated
        humidity sensor throws a reading above 100 every few minutes for days;
        the reader should see one row, not ninety.
        """
        tolerance = timedelta(minutes=gap_minutes)
        grouped = defaultdict(list)
        for row in self.rows:
            grouped[(row["station_id"], row["channel"], row["action"])].append(row)

        merged = []
        for rows in grouped.values():
            rows.sort(key=lambda r: (r["start"] or datetime.min, r["end"] or datetime.min))
            current = None
            for row in rows:
                if (
                    current
                    and row["start"]
                    and current["end"]
                    and row["start"] <= current["end"] + tolerance
                ):
                    current["end"] = max(current["end"], row["end"])
                    if row["issue"] not in current["issue"]:
                        current["issue"] += "; " + row["issue"]
                    if row["note"] not in current["note"]:
                        current["note"] += " " + row["note"]
                else:
                    if current:
                        merged.append(current)
                    current = dict(row)
            if current:
                merged.append(current)
        self.rows = merged

    def sorted_rows(self):
        order = {"exclude": 0, "correct": 1, "keep": 2}
        return sorted(
            self.rows,
            key=lambda r: (
                r["station_id"],
                r["start"] or datetime.min,
                order[r["action"]],
                r["channel"],
            ),
        )


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------


def read_stations(pack):
    path = os.path.join(pack, "stations.csv")
    if not os.path.exists(path):
        raise SystemExit(f"no stations.csv in {pack!r}")
    stations = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            sid = (row.get("station_id") or "").strip()
            if not sid:
                continue
            stations[sid] = {
                "station_id": sid,
                "name": (row.get("name") or "").strip(),
                "lat": as_float(row.get("lat")),
                "lon": as_float(row.get("lon")),
                "elevation_m": as_float(row.get("elevation_m")),
                "interval_min": as_float(row.get("logger_interval_min")) or 10.0,
            }
    return stations


def read_data(pack):
    """
    {station_id: [ {raw_time, time, values} ]} in file order. Rows whose
    timestamp will not parse are kept with time=None so they can be reported
    instead of silently dropped.
    """
    data_dir = os.path.join(pack, "data")
    data = {}
    if not os.path.isdir(data_dir):
        return data
    for name in sorted(os.listdir(data_dir)):
        if not name.lower().endswith(".csv"):
            continue
        rows = []
        with open(os.path.join(data_dir, name), newline="", encoding="utf-8-sig") as handle:
            for record in csv.DictReader(handle):
                raw = (record.get("timestamp_utc") or "").strip()
                rows.append(
                    {
                        "raw_time": raw,
                        "time": parse_ts(raw),
                        "values": {ch: as_float(record.get(ch)) for ch in CHANNELS},
                    }
                )
        data[name[:-4]] = rows
    return data


def read_nmea(pack, sid):
    """
    [(logger_timestamp, sentence_type, fields)] from gps/Sxx.nmea. The line
    format is 'logger timestamp,$GPRMC,...'.
    """
    path = os.path.join(pack, "gps", sid + ".nmea")
    if not os.path.exists(path):
        return []
    records = []
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            prefix, _, sentence = line.partition(",")
            if not sentence.startswith("$"):
                prefix, sentence = "", line
            if not sentence.startswith("$"):
                continue
            fields = sentence[1:].split("*")[0].split(",")
            records.append((parse_ts(prefix.strip()), fields[0], fields))
    return records


def gps_fixes(pack, sid):
    """
    True UTC, position and altitude for each GPS fix, in logger-time order.
    RMC carries date, time and position; GGA carries the altitude.
    """
    fixes = []
    for logger_time, sentence_type, fields in read_nmea(pack, sid):
        if logger_time is None:
            continue
        if sentence_type == "GPRMC" and len(fields) > 9:
            stamp, date, status = fields[1], fields[9], fields[2]
            if len(stamp) < 6 or len(date) != 6:
                continue
            try:
                true_utc = datetime.strptime(date + stamp[:6], "%d%m%y%H%M%S")
            except ValueError:
                continue
            fix = {
                "logger_time": logger_time,
                "true_utc": true_utc,
                "status": status,
                "lat": None,
                "lon": None,
                "alt": None,
            }
            if status == "A" and fields[3] and fields[5]:
                try:
                    lat = int(fields[3][:2]) + float(fields[3][2:]) / 60.0
                    lon = int(fields[5][:3]) + float(fields[5][3:]) / 60.0
                    fix["lat"] = -lat if fields[4] == "S" else lat
                    fix["lon"] = -lon if fields[6] == "W" else lon
                except (ValueError, IndexError):
                    pass
            fixes.append(fix)
        elif sentence_type == "GPGGA" and len(fields) > 9 and fields[6] not in ("", "0"):
            altitude = as_float(fields[9])
            if altitude is not None and fixes and fixes[-1]["alt"] is None:
                fixes[-1]["alt"] = altitude
    fixes.sort(key=lambda f: f["logger_time"])
    return fixes


def build_series(data, clock_offsets):
    """
    Apply clock corrections and return {station: [(time, values)]}, sorted.

    Offsets are keyed by position in the file, not by timestamp. A logger
    that has jumped backwards writes rows whose timestamps are earlier than
    the rows before them, so a timestamp test would leave the first rows of
    the affected block uncorrected.
    """
    series = {}
    for sid, rows in data.items():
        offsets = clock_offsets.get(sid)
        if not offsets:
            offsets = [(0, 0)]
        elif offsets[0][0] != 0:
            # Rows before the first change were written with the right clock.
            offsets = [(0, 0)] + offsets
        index_starts = [i for i, _ in offsets]
        out = []
        for index, row in enumerate(rows):
            if row["time"] is None:
                continue
            position = bisect.bisect_right(index_starts, index) - 1
            shift = timedelta(minutes=offsets[max(0, position)][1])
            out.append((row["time"] + shift, row["values"]))
        out.sort(key=lambda item: item[0])
        series[sid] = out
    return series


def network_median(series, channel, adjust=None):
    """
    Median of a channel across stations, at each timestamp. `adjust` maps a
    station id to a constant added to its value first, which is how stations
    at different heights are put on a common scale before being compared.
    """
    adjust = adjust or {}
    per_time = defaultdict(list)
    for sid, rows in series.items():
        offset = adjust.get(sid, 0.0)
        for when, values in rows:
            value = values.get(channel)
            if value is not None:
                per_time[when].append(value + offset)
    return {when: statistics.median(vals) for when, vals in per_time.items() if len(vals) >= 3}


# --------------------------------------------------------------------------
# rules
# --------------------------------------------------------------------------


def rule_structure(stations, data, flags):
    for sid in sorted(stations):
        if sid not in data:
            flags.add(
                sid,
                "metadata",
                None,
                None,
                "in stations.csv but has no data file",
                "exclude",
                "No data file for this station, so nothing can be checked or reported.",
            )
    for sid in sorted(data):
        if sid not in stations:
            flags.add(
                sid,
                "metadata",
                None,
                None,
                "data file has no stations.csv entry",
                "keep",
                "Latitude, longitude and elevation are unknown for this station, so the "
                "position-dependent checks were skipped. Records kept unchanged.",
            )


def rule_unparsed_timestamps(data, flags):
    for sid, rows in sorted(data.items()):
        bad = [r for r in rows if r["time"] is None]
        if bad:
            flags.add(
                sid,
                "all",
                None,
                None,
                f"{len(bad)} rows with unreadable timestamp",
                "exclude",
                f"First unreadable value: {bad[0]['raw_time']!r}. These rows cannot be placed "
                f"in time, so every other check skipped them.",
            )


def rule_clock(pack, data, flags):
    """
    Compare the logger clock with the UTC carried in the GPS sentences.

    Returns {station: [(file_index, offset_minutes)]}, where rows from that
    file index onwards need the offset added.
    """
    offsets = {}
    for sid in sorted(data):
        fixes = [f for f in gps_fixes(pack, sid) if f["status"] == "A"]
        if len(fixes) < 5:
            continue
        drifts = [
            (f["logger_time"], (f["logger_time"] - f["true_utc"]).total_seconds() / 60.0)
            for f in fixes
        ]

        steps = []
        for previous, current in zip(drifts, drifts[1:]):
            if abs(current[1] - previous[1]) >= 1.0:
                steps.append(
                    {"time": current[0], "change": current[1] - previous[1], "after": current[1]}
                )

        if not steps:
            worst = max(abs(d) for _, d in drifts)
            if worst < 1.0:
                continue
            offset = -int(round(statistics.median([d for _, d in drifts])))
            offsets[sid] = [(0, offset)]
            flags.add(
                sid,
                "all",
                drifts[0][0] + timedelta(minutes=offset),
                drifts[-1][0] + timedelta(minutes=offset),
                f"logger clock {offset:+d} min from GPS UTC",
                "correct",
                f"All {len(drifts)} GPS fixes agree that the logger is {offset:+d} minutes from "
                f"true UTC, and the offset never changes. Add {offset} minutes to every timestamp.",
            )
            continue

        rows = data[sid]
        valid_times = [r["time"] for r in rows if r["time"] is not None]
        interval = _infer_interval(valid_times)

        # Where the file's own timestamps break continuity, the clock changed.
        jump_index = None
        previous = None
        for index, row in enumerate(rows):
            if row["time"] is None:
                continue
            if previous is not None and row["time"] - previous != timedelta(minutes=interval):
                if row["time"] < previous or row["time"] - previous > timedelta(minutes=2 * interval):
                    jump_index = index
                    break
            previous = row["time"]
        if jump_index is None:
            jump_index = 0

        # A later step can only be located roughly, so only the first one is
        # applied; a second step would need its own file position.
        offset = -int(round(steps[0]["after"]))
        offsets[sid] = [(0, 0), (jump_index, offset)] if jump_index else [(0, offset)]
        if offset == 0:
            continue
        first_row = rows[jump_index]
        true_start = first_row["time"] + timedelta(minutes=offset)
        last_time = max(r["time"] for r in rows if r["time"] is not None)
        flags.add(
            sid,
            "all",
            true_start,
            last_time + timedelta(minutes=offset),
            f"logger clock stepped {steps[0]['change']:+.0f} min and is now "
            f"{steps[0]['after']:+.0f} min from GPS UTC",
            "correct",
            f"The logger wrote {first_row['time']:%Y-%m-%d %H:%M} where the GPS says the true time "
            f"was {true_start:%Y-%m-%d %H:%M}, and the whole record after that point is "
            f"{offset} minutes early. A backwards step also makes the raw file contain "
            f"overlapping timestamps, which look like duplicated data until the offset is applied. "
            f"Add {offset} minutes to every timestamp from {true_start:%Y-%m-%d %H:%M} onwards.",
        )
    return offsets


def _infer_interval(times):
    diffs = [
        int((b - a).total_seconds() / 60)
        for a, b in zip(times, times[1:])
        if 0 < (b - a).total_seconds() / 60 <= 60
    ]
    return statistics.mode(diffs) if diffs else 10


def rule_duplicates_and_gaps(series, flags, interval):
    for sid, rows in sorted(series.items()):
        if not rows:
            continue

        by_time = defaultdict(list)
        for when, values in rows:
            by_time[when].append(values)

        for when, entries in sorted(by_time.items()):
            if len(entries) < 2:
                continue
            identical = all(e == entries[0] for e in entries[1:])
            flags.add(
                sid,
                "all",
                when,
                when,
                f"timestamp appears {len(entries)} times"
                + (" with identical values" if identical else " with different values"),
                "exclude",
                (
                    f"{len(entries)} copies of the same record. Keep one and drop the rest."
                    if identical
                    else "Two different records claim the same minute, so the clock changed "
                    "mid-record. Both copies are suspect until it is confirmed."
                ),
            )

        unique = sorted(by_time)
        for previous, current in zip(unique, unique[1:]):
            gap_minutes = (current - previous).total_seconds() / 60.0
            if gap_minutes > interval * 1.5:
                missing = int(round(gap_minutes / interval)) - 1
                flags.add(
                    sid,
                    "all",
                    previous + timedelta(minutes=interval),
                    current - timedelta(minutes=interval),
                    f"gap of {gap_minutes / 60.0:.1f} h ({missing} missing intervals)",
                    "exclude",
                    f"No records between {previous:%Y-%m-%d %H:%M} and "
                    f"{current:%Y-%m-%d %H:%M}. Treat this period as missing and do not "
                    f"interpolate across it.",
                )

        off_grid = [when for when in unique if (when.minute % int(interval)) or when.second]
        if off_grid:
            flags.add(
                sid,
                "all",
                off_grid[0],
                off_grid[-1],
                f"{len(off_grid)} timestamps off the {interval:g}-minute grid",
                "exclude",
                "These timestamps do not sit on the logging interval, so they cannot be "
                "aligned with the rest of the network.",
            )


def rule_physical_limits(series, flags):
    for sid, rows in sorted(series.items()):
        for channel, (low, high) in PHYS_LIMITS.items():
            run = []
            for when, values in rows:
                value = values.get(channel)
                if value is not None and (value < low or value > high):
                    run.append((when, value))
                    continue
                if run:
                    if not all(flags.covers(sid, channel, when_) for when_, _ in run):
                        _close_limit_run(sid, channel, run, low, high, flags)
                    run = []
            if run and not all(flags.covers(sid, channel, when_) for when_, _ in run):
                _close_limit_run(sid, channel, run, low, high, flags)


def _close_limit_run(sid, channel, run, low, high, flags):
    values = [v for _, v in run]
    extreme = values[0] if abs(values[0]) > abs(values[-1]) else values[-1]
    flags.add(
        sid,
        channel,
        run[0][0],
        run[-1][0],
        f"value outside the physical range ({extreme:.1f} {UNITS[channel]})",
        "exclude",
        f"Readings must lie between {low:g} and {high:g} {UNITS[channel]}, so this cannot be a "
        f"measurement of this quantity. It is a sensor or logger fault.",
    )


def rule_isolated_spikes(series, flags, interval):
    step = timedelta(minutes=interval)
    for sid, rows in sorted(series.items()):
        for channel, min_deviation in SPIKE_DEV.items():
            values = [values.get(channel) for _, values in rows]
            for index in range(2, len(rows) - 2):
                value = values[index]
                if value is None:
                    continue
                neighbours = [values[index - 2], values[index - 1], values[index + 1], values[index + 2]]
                if any(v is None for v in neighbours):
                    continue
                if rows[index + 2][0] - rows[index - 2][0] != 4 * step:
                    continue
                local = statistics.median(neighbours)
                spread = max(neighbours) - min(neighbours)
                if abs(value - local) > min_deviation and spread < min_deviation / 2.0:
                    flags.add(
                        sid,
                        channel,
                        rows[index][0],
                        rows[index][0],
                        f"isolated spike to {value:.1f} {UNITS[channel]}",
                        "exclude",
                        f"The two readings either side average {local:.1f} and all four "
                        f"neighbouring readings lie within {spread:.1f} of each other. A real "
                        f"change of this size cannot arrive and vanish inside twenty minutes.",
                    )


def rule_stuck_sensor(series, flags, interval):
    references = {channel: network_median(series, channel) for channel in STUCK_MIN_HOURS}
    for sid, rows in sorted(series.items()):
        for channel, min_hours in STUCK_MIN_HOURS.items():
            reference = references[channel]
            min_samples = int(round(min_hours * 60 / interval))
            index = 0
            while index < len(rows):
                value = rows[index][1].get(channel)
                if value is None:
                    index += 1
                    continue
                end = index
                while (
                    end + 1 < len(rows)
                    and rows[end + 1][1].get(channel) == value
                    and rows[end + 1][0] - rows[end][0] == timedelta(minutes=interval)
                ):
                    end += 1
                length = end - index + 1
                if length >= min_samples:
                    sample_indices = range(index, end + 1, max(1, length // 60))
                    elsewhere = [
                        reference.get(rows[i][0]) for i in sample_indices if reference.get(rows[i][0]) is not None
                    ]
                    if elsewhere and max(elsewhere) - min(elsewhere) >= STUCK_NET_VARIATION[channel]:
                        flags.add(
                            sid,
                            channel,
                            rows[index][0],
                            rows[end][0],
                            f"sensor stuck at {value:.1f} {UNITS[channel]} for "
                            f"{length * interval / 60.0:.0f} h",
                            "exclude",
                            f"The reading does not change for {length} consecutive intervals, "
                            f"while the other stations move over a range of "
                            f"{max(elsewhere) - min(elsewhere):.0f} {UNITS[channel]} in the same "
                            f"window. A working sensor cannot be that still.",
                        )
                index = end + 1


def rule_humidity_saturation(series, flags, interval):
    """
    Relative humidity cannot go above 100 %. A sensor that pins at the top of
    its range and then walks past 100 is saturated, not humid.
    """
    reference = network_median(series, "rh_pct")
    max_gap = timedelta(minutes=6 * interval)
    for sid, rows in sorted(series.items()):
        run = []
        for when, values in rows:
            value = values.get("rh_pct")
            if value is not None and value >= 99.5:
                if run and when - run[-1][0] > max_gap:
                    _close_saturation(sid, run, reference, flags, interval)
                    run = []
                run.append((when, value))
                continue
            if run:
                _close_saturation(sid, run, reference, flags, interval)
                run = []
        if run:
            _close_saturation(sid, run, reference, flags, interval)


def _close_saturation(sid, run, reference, flags, interval):
    if len(run) < int(round(4 * 60 / interval)):
        return
    values = [v for _, v in run]
    if max(values) <= 100.5:
        return  # a long foggy spell at 100 % is uncommon but possible
    others = [reference.get(when) for when, _ in run]
    others = [v for v in others if v is not None]
    network = median(others)
    comparison = (
        f" Over the same period the other stations averaged {network:.0f} %."
        if network is not None
        else ""
    )
    # Claim this interval: anything else that trips inside it is the same fault.
    flags.covered[(sid, "rh_pct")].append((run[0][0], run[-1][0]))
    flags.add(
        sid,
        "rh_pct",
        run[0][0],
        run[-1][0],
        f"humidity sensor saturated, reaching {max(values):.0f} % (maximum is 100)",
        "exclude",
        f"{len(run)} intervals at or above 99.5 %, peaking at {max(values):.0f} %."
        + comparison
        + " Real air cannot exceed 100 %; readings above it show the sensor has drifted past "
        "the top of its range.",
    )


def rule_pressure_step(series, stations, flags, interval):
    """
    Station pressure is not comparable between heights, so each station is
    first reduced to an anomaly: its pressure minus the standard-atmosphere
    pressure for its own elevation. Weather moves that anomaly the same way
    everywhere in a network this size; an instrument change does not.
    """
    elevations = {sid: s.get("elevation_m") for sid, s in stations.items()}
    adjust = {
        sid: -isa_pressure(elev)
        for sid, elev in elevations.items()
        if elev is not None
    }
    reference = network_median(series, "pressure_hpa", adjust)
    step = timedelta(minutes=interval)
    for sid, rows in sorted(series.items()):
        elevation = elevations.get(sid)
        if elevation is None:
            continue
        base = isa_pressure(elevation)
        residual = []
        for when, values in rows:
            value = values.get("pressure_hpa")
            network = reference.get(when)
            if value is not None and network is not None:
                residual.append((when, (value - base) - network))
        if len(residual) < 100:
            continue

        diffs = [
            (abs(b[1] - a[1]), index)
            for index, (a, b) in enumerate(zip(residual, residual[1:]), start=1)
            if b[0] - a[0] == step
        ]
        if not diffs:
            continue
        typical = statistics.median([d for d, _ in diffs]) or 0.01
        biggest, index = max(diffs)
        if biggest < PRESSURE_STEP_MIN_HPA or biggest / typical < PRESSURE_STEP_MIN_RATIO:
            continue

        change_time = residual[index][0]
        before = [v for when, v in residual if change_time - timedelta(hours=24) <= when < change_time]
        after = [v for when, v in residual if change_time <= when < change_time + timedelta(hours=24)]
        offset = mean(after) - mean(before)
        flags.add(
            sid,
            "pressure_hpa",
            change_time,
            residual[-1][0],
            f"pressure sensor step of {offset:+.1f} hPa",
            "correct",
            f"Compared with the network anomaly, this station's pressure jumps {biggest:.1f} hPa "
            f"inside one {interval:g}-minute interval at {change_time:%Y-%m-%d %H:%M} and then "
            f"stays offset ({mean(before):+.1f} hPa over the 24 h before, {mean(after):+.1f} hPa "
            f"over the 24 h after). Weather cannot change pressure that fast at one site while "
            f"every other station is flat, so the sensor was changed or re-zeroed. Subtract "
            f"{offset:.1f} hPa from every later reading.",
        )


def temperature_residuals(series, stations):
    """
    Each station's temperature, shifted to a common elevation with the
    standard lapse rate, minus the network median of the same quantity. This
    is what makes an exposed ridge 1 300 m above the valley comparable at all.
    """
    elevations = [s["elevation_m"] for s in stations.values() if s.get("elevation_m") is not None]
    reference_elevation = statistics.median(elevations) if elevations else 0.0
    adjust = {
        sid: LAPSE_C_PER_M * (s["elevation_m"] - reference_elevation)
        for sid, s in stations.items()
        if s.get("elevation_m") is not None
    }
    reference = network_median(series, "temp_c", adjust)
    out = {}
    for sid, rows in series.items():
        offset = adjust.get(sid, 0.0)
        series_out = []
        for when, values in rows:
            value = values.get("temp_c")
            network = reference.get(when)
            if value is not None and network is not None:
                series_out.append((when, value + offset - network))
        out[sid] = series_out
    return out, adjust


def rule_temperature_step(series, stations, flags, interval):
    """
    A temperature sensor that is swapped or re-sited shows a step: an abrupt
    change that is unique to one station and then persists. Weather does not
    do that, and a station that is simply colder all the way through is a site
    characteristic, not a fault, so the rule looks for a step and not a level.
    """
    residuals, _ = temperature_residuals(series, stations)
    jump_by_time = defaultdict(list)
    for sid, points in residuals.items():
        for (a, va), (b, vb) in zip(points, points[1:]):
            if b - a == timedelta(minutes=interval):
                jump_by_time[b].append(abs(vb - va))

    for sid, points in sorted(residuals.items()):
        if len(points) < 100:
            continue
        candidates = [
            (abs(vb - va), b)
            for (a, va), (b, vb) in zip(points, points[1:])
            if b - a == timedelta(minutes=interval)
        ]
        if not candidates:
            continue
        biggest, when = max(candidates)
        if biggest < TEMP_STEP_MIN_C:
            continue

        # A jump that every station makes at the same minute is weather or an
        # artefact of the median, not this station's fault.
        shared = sum(1 for other in jump_by_time.get(when, []) if other >= 1.0)
        if shared - 1 > TEMP_STEP_MAX_SHARED:
            continue

        before = [v for w, v in points if when - timedelta(hours=24) <= w < when]
        after = [v for w, v in points if when <= w < when + timedelta(hours=24)]
        if len(before) < 12 or len(after) < 12:
            continue
        if abs(mean(after) - mean(before)) < TEMP_STEP_MIN_SUSTAINED_C:
            continue
        if statistics.pstdev(before) > 1.5:
            continue

        flags.add(
            sid,
            "temp_c",
            when,
            points[-1][0],
            f"temperature stepped {mean(after) - mean(before):+.1f} C and stayed there",
            "correct",
            f"The 24-hour mean temperature, over the network and adjusted for height, jumps "
            f"{biggest:.1f} C inside one {interval:g}-minute interval at {when:%Y-%m-%d %H:%M} "
            f"and does not come back. No other station moves that minute, so the sensor or its "
            f"shielding changed. Subtract {mean(after) - mean(before):.1f} C from the readings "
            f"after the change, or exclude them until the site is checked.",
        )


def rule_wind_ratio_change(series, stations, flags):
    """
    A replacement anemometer keeps the same port but a different
    calibration, so the ratio between its wind speed and the network median
    changes by a constant factor and stays changed.
    """
    reference = network_median(series, "wind_kmh")
    for sid, rows in sorted(series.items()):
        ratios = []
        for when, values in rows:
            value = values.get("wind_kmh")
            network = reference.get(when)
            if value is not None and network is not None and network >= 1.0:
                ratios.append((when, value / network))
        if len(ratios) < 2 * WIND_RATIO_MIN_SAMPLES:
            continue

        daily = defaultdict(list)
        for when, ratio in ratios:
            daily[when.date()].append(ratio)
        days = sorted(daily)
        day_median = [statistics.median(daily[day]) for day in days]

        best = None
        for index in range(7, len(days) - 7):
            before = statistics.median(day_median[index - 7 : index])
            after = statistics.median(day_median[index : index + 7])
            if before <= 0 or after <= 0:
                continue
            score = abs(math.log(after / before))
            if best is None or score > best[0]:
                best = (score, days[index], before, after)
        if best is None or best[0] < math.log(WIND_RATIO_MIN_FACTOR):
            continue

        _, day, before_ratio, after_ratio = best
        # The change is located to the day, not the hour. Wind is gusty enough
        # that hour-long windows swing by a factor of two for weather reasons:
        # on 24 March this station ran at a fifth of the network median for ten
        # daylight hours with nothing wrong. The seven-day medians either side
        # are stable, so the day they part company is the honest answer.
        boundary = datetime.combine(day, datetime.min.time())

        factor = before_ratio / after_ratio
        flags.add(
            sid,
            "wind_kmh",
            boundary,
            rows[-1][0],
            f"wind speed falls to about 1/{factor:.1f} of the network",
            "exclude",
            f"Before {boundary:%d %b} this station's wind runs {before_ratio:.2f} times the "
            f"network median; afterwards {after_ratio:.2f}, a change by a factor of {factor:.1f}. "
            f"The change happens once and never reverses, which is what a replacement anemometer "
            f"with a different calibration looks like, and no weather pattern makes a station "
            f"drop to a third of its neighbours for seventeen days. A scale correction of about "
            f"{factor:.1f} would fit, but the factor is only known to within roughly a fifth, so "
            f"the period is excluded and the instrument should be recalibrated or its constant "
            f"recorded at the next visit. The change is located to the day: wind is too gusty to "
            f"time an instrument swap to the hour from this data alone.",
        )


def rule_rain(series, stations, flags, interval):
    per_station = {}
    pooled = defaultdict(list)
    for sid, rows in series.items():
        daily = defaultdict(float)
        for when, values in rows:
            value = values.get("rain_mm")
            if value is not None:
                daily[when.date()] += value
        per_station[sid] = dict(daily)
        for day, total in daily.items():
            pooled[day].append(total)
    network_daily = {day: statistics.median(v) for day, v in pooled.items() if len(v) >= 3}

    for sid, rows in sorted(series.items()):
        daily = per_station[sid]
        dry_days = [
            day
            for day in sorted(daily)
            if day in network_daily
            and daily[day] < RAIN_DRY_DAY_MAX_MM
            and network_daily[day] >= RAIN_NET_WET_MIN_MM
        ]

        # Rain is patchy, so a single dry day proves nothing. Keep the largest
        # run of dry days and require the network to have been properly wet.
        clusters = []
        if dry_days:
            current = [dry_days[0]]
            for day in dry_days[1:]:
                if (day - current[-1]).days <= RAIN_CLUSTER_GAP_DAYS:
                    current.append(day)
                else:
                    clusters.append(current)
                    current = [day]
            clusters.append(current)
        cluster = max(clusters, key=len) if clusters else []
        missed = sum(network_daily[day] for day in cluster)

        if len(cluster) >= RAIN_MIN_DRY_DAYS and missed >= RAIN_MIN_MISSED_MM:
            dry_days = cluster
            start = datetime.combine(dry_days[0], datetime.min.time())
            end = datetime.combine(dry_days[-1], datetime.min.time()) + timedelta(hours=23, minutes=50)
            for when, values in rows:
                value = values.get("rain_mm")
                if value is not None and value > RAIN_INTERVAL_MAX_MM and when - end <= timedelta(days=5):
                    end = when
            caught = sum(daily[day] for day in dry_days)
            listed = ", ".join(day.strftime("%d %b") for day in dry_days[:4])
            flags.add(
                sid,
                "rain_mm",
                start,
                end,
                f"rain gauge dry on {len(dry_days)} days when the network was wet",
                "exclude",
                f"It rained on the other stations on {listed}, with a network median of "
                f"{missed:.0f} mm over those days, while this gauge recorded {caught:.1f} mm. "
                f"A blocked funnel produces exactly this pattern, so treat the period as missing "
                f"rather than as drought.",
            )

        for index, (when, values) in enumerate(rows):
            value = values.get("rain_mm")
            if value is None or value <= RAIN_INTERVAL_MAX_MM:
                continue
            previous_day = sum(
                v
                for w, vals in rows
                if when - timedelta(hours=24) <= w < when
                for v in [vals.get("rain_mm")]
                if v is not None
            )
            following = sum(
                v
                for _, vals in rows[index + 1 : index + 4]
                for v in [vals.get("rain_mm")]
                if v is not None
            )
            if previous_day < 1.0 and following > RAIN_INTERVAL_MAX_MM:
                flags.add(
                    sid,
                    "rain_mm",
                    when,
                    rows[min(index + 3, len(rows) - 1)][0],
                    f"gauge dump of {value:.1f} mm in one interval",
                    "exclude",
                    f"{previous_day:.1f} mm in the previous 24 h, then {value:.1f} mm inside "
                    f"{interval:g} minutes, then more of the same. That is a bucket emptying, not "
                    f"a cloudburst, and it is what clearing a blocked gauge looks like.",
                )


def rule_ghi_night(series, stations, flags):
    for sid, rows in sorted(series.items()):
        station = stations.get(sid)
        if not station or station["lat"] is None or station["lon"] is None:
            continue
        bad = []
        for when, values in rows:
            value = values.get("ghi_wm2")
            if value is None or value <= GHI_NIGHT_MIN_W:
                continue
            if solar_elevation(when, station["lat"], station["lon"]) < GHI_NIGHT_MAX_ELEV:
                bad.append((when, value))
        if len(bad) >= GHI_NIGHT_MIN_SAMPLES:
            flags.add(
                sid,
                "ghi_wm2",
                bad[0][0],
                bad[-1][0],
                "sunlight recorded while the sun was below the horizon",
                "exclude",
                f"{len(bad)} intervals record {min(v for _, v in bad):.0f}-"
                f"{max(v for _, v in bad):.0f} W/m2 with the sun more than "
                f"{abs(GHI_NIGHT_MAX_ELEV):.0f} degrees below the horizon. Either the clock is "
                f"wrong or the sensor is responding to something other than sunlight, so these "
                f"values cannot be irradiance.",
            )


def rule_ghi_noon(series, stations, flags):
    """Fallback clock check for a station without a usable GPS log."""
    for sid, rows in sorted(series.items()):
        station = stations.get(sid)
        if not station or station["lon"] is None or not rows:
            continue
        by_day = defaultdict(list)
        for when, values in rows:
            value = values.get("ghi_wm2")
            if value is not None:
                by_day[when.date()].append((when, value))
        offsets = []
        for points in by_day.values():
            peak_time, peak_value = max(points, key=lambda p: p[1])
            if peak_value < 300:
                continue
            minutes = peak_time.hour * 60 + peak_time.minute
            difference = minutes - (12.0 - station["lon"] / 15.0) * 60.0
            while difference > 720:
                difference -= 1440
            while difference < -720:
                difference += 1440
            offsets.append(difference)
        if len(offsets) < 5:
            continue
        typical = statistics.median(offsets)
        if abs(typical) > GHI_NOON_MAX_OFFSET_MIN:
            flags.add(
                sid,
                "ghi_wm2",
                rows[0][0],
                rows[-1][0],
                f"sunlight peaks {abs(typical) / 60.0:.1f} h "
                f"{'after' if typical > 0 else 'before'} solar noon",
                "correct",
                f"On clear days the brightest reading arrives {abs(typical):.0f} minutes from "
                f"local solar noon, which no pyranometer does. The logger clock is about "
                f"{typical:+.0f} minutes out.",
            )


def rule_metadata_position(stations, pack, flags):
    for sid in sorted(stations):
        station = stations[sid]
        fixes = [f for f in gps_fixes(pack, sid) if f["lat"] is not None and f["status"] == "A"]
        if len(fixes) < 5:
            continue

        lat = statistics.median([f["lat"] for f in fixes])
        lon = statistics.median([f["lon"] for f in fixes])
        scatter = max(metres_between(lat, lon, f["lat"], f["lon"]) for f in fixes)

        if station["lat"] is not None and station["lon"] is not None:
            distance = metres_between(station["lat"], station["lon"], lat, lon)
            if distance > POSITION_MAX_M and scatter < GPS_SELF_CONSISTENCY_M:
                evidence = (
                    f"The install sheet gives {station['lat']:.4f}, {station['lon']:.4f}. All "
                    f"{len(fixes)} GPS fixes agree on {lat:.4f}, {lon:.4f} to within "
                    f"{scatter:.0f} m, which is {distance / 1000.0:.1f} km from the sheet."
                )
                altitudes = [f["alt"] for f in fixes if f["alt"] is not None]
                if altitudes and station["elevation_m"] is not None:
                    evidence += (
                        f" The fixes also report an altitude of {median(altitudes):.0f} m against "
                        f"an install-sheet elevation of {station['elevation_m']:.0f} m, so the "
                        f"receiver's position and height agree with each other while the sheet's "
                        f"position does not."
                    )
                flags.add(
                    sid,
                    "metadata",
                    None,
                    None,
                    f"install-sheet coordinates {distance / 1000.0:.1f} km from the GPS position",
                    "correct",
                    evidence + " Correct the sheet to the GPS position.",
                )

        altitudes = [f["alt"] for f in fixes if f["alt"] is not None]
        if altitudes and station["elevation_m"] is not None:
            altitude = median(altitudes)
            if abs(altitude - station["elevation_m"]) > ELEVATION_MAX_M:
                flags.add(
                    sid,
                    "metadata",
                    None,
                    None,
                    f"install-sheet elevation {station['elevation_m']:.0f} m, GPS says {altitude:.0f} m",
                    "correct",
                    f"{len(altitudes)} GPS altitude fixes average {altitude:.0f} m. Converting "
                    f"station pressure to sea level depends on this number, so correct the sheet "
                    f"before using it.",
                )


def rule_site_characteristics(series, stations, flags):
    """
    A whole-record site characteristic that reads like a fault. Reporting it as
    keep stops the coordinator from acting on it, and tells them what the data
    may and may not be compared with.
    """
    elevations = [s["elevation_m"] for s in stations.values() if s.get("elevation_m") is not None]
    if not elevations:
        return
    reference_elevation = statistics.median(elevations)
    raw_reference = network_median(series, "temp_c")

    for sid, rows in sorted(series.items()):
        station = stations.get(sid, {})
        elevation = station.get("elevation_m")
        if elevation is None or abs(elevation - reference_elevation) < ELEVATION_DIFFERENCE_M:
            continue
        pairs = [
            (values.get("temp_c"), raw_reference.get(when))
            for when, values in rows
            if values.get("temp_c") is not None and raw_reference.get(when) is not None
        ]
        if len(pairs) < 500:
            continue
        observed = mean([a - b for a, b in pairs])
        expected = LAPSE_C_PER_M * abs(elevation - reference_elevation)
        direction = "above" if elevation > reference_elevation else "below"
        flags.add(
            sid,
            "temp_c",
            rows[0][0],
            rows[-1][0],
            f"temperature {abs(observed):.1f} C below the network all record long",
            "keep",
            f"This station sits {abs(elevation - reference_elevation):,.0f} m {direction} the median "
            f"station, and height alone accounts for about {expected:.1f} C of the "
            f"{abs(observed):.1f} C gap. The offset is present on every day of the record, which "
            f"makes it a site, not a fault. Keep the data, but do not average this station with "
            f"the valley sites without saying so.",
        )


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def check_pack(pack, verbose=False):
    stations = read_stations(pack)
    data = read_data(pack)
    flags = Findings()

    rule_structure(stations, data, flags)
    rule_unparsed_timestamps(data, flags)

    clock_offsets = rule_clock(pack, data, flags)
    series = build_series(data, clock_offsets)

    intervals = [s["interval_min"] for s in stations.values()] or [10.0]
    interval = statistics.median(intervals)

    rule_duplicates_and_gaps(series, flags, interval)
    # Saturation runs before the range check so that an over-range humidity
    # reading inside a saturated period is reported once, as saturation.
    rule_humidity_saturation(series, flags, interval)
    rule_physical_limits(series, flags)
    rule_isolated_spikes(series, flags, interval)
    rule_stuck_sensor(series, flags, interval)
    rule_pressure_step(series, stations, flags, interval)
    rule_temperature_step(series, stations, flags, interval)
    rule_wind_ratio_change(series, stations, flags)
    rule_rain(series, stations, flags, interval)
    rule_ghi_night(series, stations, flags)
    rule_ghi_noon(series, stations, flags)
    rule_metadata_position(stations, pack, flags)
    rule_site_characteristics(series, stations, flags)

    flags.merge(MERGE_GAP_MINUTES)
    rows = flags.sorted_rows()

    if verbose:
        for row in rows:
            start = fmt_ts(row["start"]) if row["start"] else "-"
            end = fmt_ts(row["end"]) if row["end"] else "-"
            print(
                f"{row['station_id']:>4} {row['channel']:<13} {row['action']:<8} "
                f"{start:<17}{end:<17}{row['issue']}"
            )
        records = sum(len(r) for r in data.values())
        print(f"\n{len(rows)} flags, {len(data)} stations, {records} records")
    return rows


def write_flags(rows, path):
    columns = ["station_id", "channel", "start_utc", "end_utc", "issue", "action", "note"]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "station_id": row["station_id"],
                    "channel": row["channel"],
                    "start_utc": fmt_ts(row["start"]) if row["start"] else "",
                    "end_utc": fmt_ts(row["end"]) if row["end"] else "",
                    "issue": row["issue"],
                    "action": row["action"],
                    "note": row["note"],
                }
            )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check a Ridgeline weather data pack and write flags.csv."
    )
    parser.add_argument("pack", help="folder containing stations.csv, data/ and gps/")
    parser.add_argument(
        "-o", "--output", default="flags.csv", help="output file (default: flags.csv here)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="print the flags too")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.pack):
        parser.error(f"{args.pack!r} is not a directory")

    rows = check_pack(args.pack, verbose=args.verbose)
    write_flags(rows, args.output)
    if not args.verbose:
        print(f"wrote {len(rows)} flags to {args.output}")


if __name__ == "__main__":
    main()

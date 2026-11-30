Aarya suhas kudale
kudaleaarya21@gmail.com
3-MINUTE VIDEO LINK:https://youtu.be/enU0Vpp_Ce4
Run: python qc_check.py <path-to-data-pack>

Repo: https://github.com/aaryak21/aeron-assignment.git

# Ridgeline weather network — data quality check

A checker for the six-week, eight-station pack, the `flags.csv` it produces,
and a two-page report written for the network coordinator.

Python 3.8 or newer, standard library only. No packages, no network, no
services. It runs on Windows, macOS or Linux.

## What is here

| File | What it is |
|---|---|
| `qc_check.py` | The checker. Takes a pack folder, writes `flags.csv` |
| `flags.csv` | The output for the pack I was given: 14 findings |
| `report.html` | Two-page A4 report for the coordinator |
| `report.pdf` | The same report, printed from `report.html` — two A4 pages, verified |
| `DECISIONS.md` | The five written answers |
| `ai_logs/` | Exported AI conversations |

The data pack itself is not in this repository.

## How to run it

```
python qc_check.py path/to/data_pack
```

That writes `flags.csv` into the folder you ran it from. Add `-v` to also
print the findings, and `-o name.csv` to write somewhere else.

The pack folder needs `stations.csv`, `data/Sxx.csv` and, if you have them,
`gps/Sxx.nmea`. Everything else is optional: with no GPS folder the clock
checks are skipped and the irradiance-versus-sun check takes over, so a pack
without GPS still gets checked.

## What each check does

The checks run in a fixed order, because later ones depend on earlier ones
being right. A station whose clock is six hours out shows duplicated
timestamps, sunlight at midnight and an apparent step in every channel; if
the clock were not settled first, that one fault would be reported five times.

| Check | What it looks for | Action it can give |
|---|---|---|
| File structure | A station in the sheet with no data file, or a data file with no sheet entry | `exclude` / `keep` |
| Unreadable timestamps | Rows whose `timestamp_utc` will not parse | `exclude` |
| **Clock** | The logger's timestamp against the UTC carried in the `$GPRMC` sentence. Locates where the file's own timestamps stop being continuous, so a backwards jump is corrected in the right place | `correct` |
| Duplicates | One timestamp with identical copies, or with two different records | `exclude` |
| Gaps | A jump in timestamps larger than 1.5 intervals, with the number of missing intervals | `exclude` |
| Grid | Timestamps off the logging interval | `exclude` |
| Physical limits | Values that cannot exist: −40 °C sentinels, 85 °C, humidity above 100 %, negative irradiance | `exclude` |
| Isolated spikes | One reading far from four agreeing neighbours, inside 20 minutes | `exclude` |
| Stuck sensors | A channel bit-identical for hours while the rest of the network moves | `exclude` |
| Humidity saturation | Pinned at 100 % and drifting above it for at least four hours | `exclude` |
| Pressure step | A station's pressure anomaly jumps inside one interval. Anomaly = pressure minus standard-atmosphere pressure for that station's height | `correct` |
| Temperature step | An abrupt, station-specific shift in height-adjusted temperature that persists | `correct` |
| Wind ratio change | The ratio of a station's wind to the network median changes by more than 2.2× and stays changed | `exclude` |
| Rain under-catch | Days this gauge is dry while the network is properly wet, plus the flush that follows a cleared funnel | `exclude` |
| Rain dump | More than 5 mm in one interval after a dry day | `exclude` |
| Sunlight at night | Irradiance while the sun is more than 5° below the horizon | `exclude` |
| Sunlight peak | Clear-day peak far from local solar noon — a clock check for stations with no GPS | `correct` |
| Position and height | Install-sheet latitude, longitude and elevation against hundreds of GPS fixes | `correct` |
| Site characteristics | A whole-record offset that is the site, not the instrument: e.g. a station 1.3 km above the rest | `keep` |

Two design choices worth knowing about:

* **Findings are merged.** A saturated humidity sensor throws a reading above
  100 % every few minutes for four days. That is one fault, so it is one row.
* **Nothing is hardcoded.** No station id, date or value appears in the
  checker. Every threshold is a physical or statistical constant, so it runs
  unchanged on a pack it has not seen.

## What it found in this pack

14 findings: 10 `exclude`, 3 `correct`, 1 `keep`. 98.2 % of station-channel
intervals are usable for the spring summary once the two corrections are
applied. The five station-channels that lose data are S03 temperature (8 %),
S04 rain (11 %), S05 humidity (8 %), S07 wind (41 %) and S08 everything
(4.8 %, one gap and one duplicated day).

The short version:

* **S06's logger clock is six hours slow** from 24 March. The battery swap set
  it from a display showing local time. Correctable with certainty: the GPS
  proves the offset, and after adding it S06 has no sunlight at night and its
  daily peak sits 10 minutes from solar noon, like every other station.
* **S02's pressure board reads 6.5 hPa high** from 21 March 17:20, after the
  spare was fitted without calibration.
* **S07's replacement anemometer reads about a third of the true wind** from
  26 March.
* **S03's temperature sensor froze at exactly 6.5 °C for 80 hours** and wrote
  four impossible values elsewhere.
* **S05's humidity sensor saturated** at 100–105 % for four days while the
  network fell to 17 %.
* **S04's rain gauge was blocked** and then dumped 33 mm in half an hour.
* **S08 lost 35.8 hours** and stored one day twice.
* **S05's install sheet puts the station 20.5 km from where its GPS insists
  it is.** The fixes agree with each other to 10 m and their altitude matches
  the sheet's elevation, so the sheet is the wrong one.

## Verification I did

* Ran the checker on the pack: 14 findings, about 5 seconds.
* Built a second pack with every station renamed, a +90 minute clock step
  injected at a different station, a stuck wind sensor, a blocked rain gauge
  and one GPS log deleted. All faults were found under the new ids, the new
  faults were found, and nothing crashed.
* Cross-checked every flag by hand against the raw rows and the maintenance
  log. The two indirect ones are worth naming: the clock step is confirmed
  by the irradiance-sun check and by the record ending exactly on the pack's
  last interval once six hours are added; the pressure step is confirmed by
  the maintenance note ("swapped the pressure board around 11 am", and
  17:20 UTC is 11:20 local).

## What I did not get to

* **Absolute calibration.** There is no reference instrument in this pack, so
  nothing here proves a sensor is right in absolute terms — only that it
  agrees with its neighbours and with physics. S02's 6.5 hPa is measured
  against the network, not against a barometer.
* **S07's wind factor is ±20 %**, which is why its wind is excluded rather
  than corrected. The three reasonable ways to estimate it give 2.9, 3.6 and
  4.0. A visit with the anemometer's datasheet would settle it.
* **The start of S04's rain blockage is only provable from 29 March.** The
  log suggests mid-March, but the gauge behaved normally until the end of the
  month, so the flag covers what the data supports.
* **No unit tests.** The two packs are the tests. A proper suite would
  synthesise faults on a clean base, which is the right next step.
* **Wind direction** is checked for range and stuck values only. Comparing a
  direction between stations is not meaningful, so no cross-station test.

## Assumptions I made

* The install sheet's elevation is right and its position may be wrong. Every
  other station's GPS agrees with its sheet to within 15 m, so a 20.5 km
  disagreement is a transcription error, and the altitude evidence says which
  end is wrong.
* Maintenance-log times are local (MDT, UTC−6). The pressure swap at "around
  11 am" lands at 17:20 UTC and the rain-gauge clean at "around 10" lands at
  16:10 UTC, which confirms it.
* A correction is only offered when it can be measured. S02 gets an offset
  because the step is 6.5 hPa and stable; S07 gets an exclusion because the
  factor is not known well enough to apply.

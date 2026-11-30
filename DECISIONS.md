# Decisions

## 01. The visit

**S06, South Hills Fire Station.** Its clock is six hours slow from 24 March
and every channel is shifted, so the station is unusable until it is reset.

Start with the time source: the battery swap most likely set it from a display
showing local time, and local is MDT, six hours behind UTC, so 11:00 was
written for 17:00. Confirm the GPS sync is on, set UTC, verify against the
`$GPRMC` sentence rather than the screen, and check the backup cell, since a
logger that forgets the time on a swap probably has a flat one.

S07 was the alternative, one channel and a constant away from recovery. I chose
S06 because it is wrong in everything and recurs silently: a six-hour error
still reads as a plausible time. S07's loss is bounded and was logged on the
day, so it can wait.

## 02. My least certain call

**S07's wind: excluded, not corrected.** It reads 0.28 times the network median
with an intercept of 0.02, which is how a reed switch with fewer pulses per
revolution behaves, so a multiplier looks fair. But my estimates disagree: 2.9
from the slope ratio, 3.6 from the ratio of means, 4.0 from the median ratio.
S07 was not the median before the swap either, its fit was 2.45 + 0.80 times
the network with an R² of 0.33, so the slope cannot be inverted cleanly, and a
factor picked from that range would be invented data. The datasheet, or an hour
beside a known instrument, would settle it.

## 03. Where the AI was wrong

**The comparison was physically meaningless.** The first version compared
pressure and temperature to the raw network median. Pressure falls 12 hPa per
100 m and temperature 0.65 °C, and these stations span 1,437 m to 2,913 m, so
one station leaving the median moved every residual. It reported a −4.5 hPa
step on all eight stations in one day, and S01 at −11.4 °C for eight days. S01
is 1,300 m above the rest. Eight stations failing together is one broken
assumption, not eight sensors. Fixed by comparing pressure anomalies against
the standard atmosphere and height-adjusting temperature.

**The clock fix hit the wrong rows.** Keyed on `timestamp >= 16:00`, which reads
correctly, but the jump goes backwards, so the first rows stamped 10:10 belong
to 16:10 and went uncorrected while the offset looked right. The sun check
caught it: 15 daytime readings with the sun below the horizon, zero at every
other station, zero after correcting by file position. I do not trust a
time-based fix to a time problem now.

The rain rule also flagged two dry days while the network was wet. Rain is
patchy, so it now needs a substantial missed total.

## 04. Next year, on 500 stations

**Change.** Flags become stateful, opened once and re-reported only when they
change. Each station gets its own baseline rather than a network median, which
at 500 stations is a different population at every timestamp. Severity tiers,
one of which wakes somebody. The clock check runs fleet-wide first.

**Drop.** Single-sample spikes, which become cleaning not alerts. Whole-record
keep notes, which become a site profile. Anything firing across many stations
in one day, suppressed as an assumption error.

**Refuse to automate.** Whether a plausible extreme is real; a 60 m/s gust is a
fault on a calm day. Any deletion. Recalibrate versus replace. Corrections whose
size cannot be measured, like S07's.

## 05. By hand: when is the sun highest at S04 on 20 March 2025?

S04 is at 105.146° W, and the Earth turns 15° an hour, so local solar time runs
105.146 / 15 = **7.01 hours** behind UTC, or 7 h 01 m.

Mean noon adjusted by the equation of time, the sun being about 7.5 minutes slow
on 20 March, is 12:07 local mean. So 12:07 + 7 h 01 m = **19:08 UTC**, or
1:08 pm on the local clock.

Cross-check: the brightest reading that day is 830 W/m² at 19:40, and network
daily peaks sit within about fifteen minutes of solar noon, median offset −11 to
+10 minutes.

It matters because it comes from astronomy, not the network, so neither the
logger clock nor the GPS has to be believed. That is how S06's error was
confirmed independently.

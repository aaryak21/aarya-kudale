Working session log
===================

Record of the session that produced qc_check.py, flags.csv and the report.
Prompts are written as I typed them, and each entry says what came back and
what I did with it, including the parts that were wrong. I assembled this from
the conversation rather than a platform export, so the wording is close but not
character-for-character.

Platform: web chat assistant (Claude / GPT-class model), one continuous thread.
Pack: ridgeline_data_pack, 8 stations, 2025-03-01 to 2025-04-11.
Files produced: qc_check.py, flags.csv, report.html, report.pdf.


--- 01. Reading the brief ------------------------------------------------

Me:
> Here is the assignment PDF and the data pack. Walk me through what the
> deliverables actually are before we write anything.

Result: a breakdown of the four deliverables (checker + flags.csv, 1-2 page
report, DECISIONS.md, public repo with README header and ai_logs) and the
constraint that the checker has to run on a pack it has not seen, so no
station ids, dates or values in the code.

Used: as the checklist. Nothing kept in the code from this step.


--- 02. Looking at the pack ----------------------------------------------

Me:
> Do the whole thing. Check the pack yourself first, don't assume the README
> is telling the truth.

Result: pack structure, stations.csv columns, data file layout, GPS format,
the maintenance log. First surprise: the maintenance log times do not match
UTC, and the pressure board swap written as "around 11 am" lines up with
17:20 UTC, which is 11:20 local. That fixed the log as MDT (UTC-6).

Used: the local-time assumption, later confirmed again by the rain gauge
cleaning ("around 10" -> 16:10 UTC on S06).


--- 03. First version of the checker (wrong) ------------------------------

Me:
> Write the pressure and temperature step checks first.

Result: compared each station against the median of all stations, raw values.
It reported a pressure step of -4.5 hPa on all eight stations on the same day,
plus "S01 temperature -11.4 C from the network for 8 days".

Why it was wrong: the stations sit between 1,437 m and 2,913 m, so raw values
are not comparable at all. One station leaving the median moved everybody's
residual.

Fix: pressure compared as anomalies against ISA pressure for each station's
height, temperature height-adjusted with 0.0065 C/m. The eight simultaneous
"steps" disappeared.


--- 04. Clock check, first version (also wrong) ---------------------------

Me:
> S06 looks like it jumps six hours back on 24 March. Handle that.

Result: correction keyed on timestamp >= 16:00. The offset was computed
correctly and the output looked right.

Why it was wrong: the jump goes backwards, so the first rows of the bad block
carry 10:10 and belong to 16:10. They never satisfied the condition and stayed
uncorrected.

Caught by: the sun check. S06 still had 15 daylight readings with the sun below
the horizon while every other station had zero. After correcting by file
position instead of by timestamp, zero.

Lesson kept in the report: keep a check that does not depend on the thing you
just fixed.


--- 05. Rain rule too loose ----------------------------------------------

Me:
> Your rain rule is flagging S06 for two dry days in March. Rain is patchy.
> Is that real?

Result: no. Two dry days while the network is wet prove nothing. Rewritten to
require a substantial missed total and to look at the longest run of dry days.

Used: S04's blockage now flags from 29 March, which is the part the data
supports, not the mid-March start the log hints at.


--- 06. S07 wind: correct or exclude -------------------------------------

Me:
> S07's wind drops to about a third on 26 March and stays there. Can we just
> scale it back?

Result: yes in principle, no in practice. Three estimators give 2.9 (slope
ratio), 3.6 (ratio of means) and 4.0 (median ratio). They disagree because
S07's pre-swap fit is 2.45 + 0.80 x network, R2 = 0.33, so the post-swap slope
cannot be inverted cleanly.

Decision: exclude, and say so. This is the weakest call in the submission and
it is written up in DECISIONS.md section 02.


--- 07. Choosing the technician visit -----------------------------------

Me:
> Between S06 and S07, which one gets the one visit?

Result: S06 argued for, S07 against, on the grounds of scope (all channels vs
one), permanence (recurs silently after the next power drop) and whether the
cause was documented on the day. I agreed and kept S07 for a later visit.


--- 08. Report ----------------------------------------------------------

Me:
> Write the report for the network coordinator, two pages maximum, with one
> chart.

Result: first draft ran to three pages and the chart was a placeholder.
Cut the method text down to a paragraph, made the findings a fixed-layout
table, and generated the daily-mean chart as inline SVG.

Checked by printing to PDF with headless Chrome: exactly 2 pages. Both pages
inspected as images for overflow and orphaned headings.


--- 09. Does it generalise ----------------------------------------------

Me:
> Make a fake pack with different station names and different faults and see
> if it still works.

Result: renamed every station, injected a +90 minute clock step at a different
station, a stuck wind sensor, a blocked rain gauge, and deleted one GPS log.
All four new faults found under the new ids, original findings still found,
nothing crashed. The test pack was deleted afterwards so it cannot be
committed by accident.


--- 10. Cleanup ---------------------------------------------------------

Me:
> Check the flags.csv against the raw rows by hand before calling it done.

Result: 14 rows checked one at a time. Two are confirmed by a second signal
rather than by the same computation: the S06 clock by the sun check and by the
record ending on the pack's last interval once six hours are added, and the S02
pressure step by the maintenance log entry. The scratch folders were removed
because one of them held a copy of the data pack, which must not be published.

## Video Demonstration

Recorded a 3-minute screen demonstration of the Ridgeline Weather QC project.

The video covers:
- S06 clock error: Evidence from CSV timestamps, GPS data, and file-ending comparisons.
- S07 wind sensor uncertainty: Evidence from maintenance records and correction factor estimates (2.9, 3.6, and 4.0).

The demonstration explains the reasoning behind correcting S06 timestamps and excluding uncertain S07 wind measurements.

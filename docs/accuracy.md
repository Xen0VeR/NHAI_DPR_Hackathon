# Accuracy

**Read this first.** The tool was measured on three kinds of material.

1. **The hackathon sample package, NH-753B** (13 files: Schedules A to D, the
   main report, two further reports, the TCS schedule, three drawing volumes
   and two workbooks). It arrived on 14 December, a few hours before the
   deadline. Part A0 reports what the tool found. Its main findings were
   checked against the pages; nothing in it was labelled, so there is no
   accuracy figure for it.
2. **Five other real reports** (four projects) that the team supplied on
   12 December. Part A reports the findings and a blind extraction score.
3. **A synthetic package** written by `dprcheck synth`, with planted errors and
   label files built by rule. Part B. Those numbers show that each stage works;
   they are not an accuracy on real documents.

Hand typed label files of the team (`labels/README.md`) do not exist yet. The
labels of Part A were typed from page images by an independent AI reader that
had no access to the tool's output, on pages drawn at random with a fixed
seed. They are blind, but they are not human labels.

Measured on 12 December 2026 on one workstation (64 CPU threads, one NVIDIA
RTX PRO 6000 with 98 GB). Seed 20261212.

# Part A0: the hackathon sample package (NH-753B)

`data/nh753b/` with the roles of `manifest.yaml`: Schedule A as *existing
site* (read, not checked), Schedules B, C, D and the TCS schedule as technical
schedules, the main report and the pavement report as reports, the cost
estimate workbook as BOQ. Fallbacks only: 734 pages, 95 s (ingest 23 s, tables
37 s, sheets 16 s, title blocks 18 s; two of the drawing files are 300 to 370 MB).

| | |
|---|---|
| Tables found | 589, plus 156 drawing title blocks |
| Tables used in the checks | 50 (1,018 rows): 23 structure lists, 5 section schedules, 1 summary of structures, 21 cost tables |
| Structures matched between Schedule B and the main report | 33: 7 VUP, 12 LVUP, 12 PUP, 2 flyovers |
| Road sections matched between Schedule B and the TCS schedule | 126 of 126 |
| BOQ items with quantity, rate and amount | 150 |

## What agrees

- All 33 matched structures have the same chainage and the same span
  arrangement in Schedule B and in the main report.
- The cross section schedule inside Schedule B and the separate TCS schedule
  agree in all 126 sections (range, length, TCS type), with no gap or overlap.
- Quantity times rate equals the amount for all 150 BOQ items that carry the
  three values.

## What differs

38 findings: 4 auto, 34 review. Without the 17 advisories:

| Finding | Rule | Checked |
|---|---|---|
| A major bridge is at Km 147+960 in the table of structures with footpaths (Schedule B, page 33) and at Km 147+970 in the list of major bridges (Schedule B, page 41) | C04 | yes, page 41 as an image and page 33 from its text |
| The summary of the main report (Table 6-8) states 11 pedestrian underpasses; its own list (Table 6-12) has 12 rows, and Schedule B lists 12 | K03 (two findings) | yes, Table 6-8 as an image and the 12 rows of Table 6-12 from the text |
| "Sub Estimate No. 8: Grade Separated Structure" is 66,77,49,148 in the cost workbook (sheet RECAP (HAM)) and Rs. 66,95,97,807 in Table 10-1 of the main report | C06 | from the extracted cells |
| "Sub Estimate No. 17: Bus Bay" is 90,10,982 in the workbook and Rs. 78,84,312 in the report | C06 | from the extracted cells |
| "Total Estimated Project Cost (A+ii+iii+iv)" equals B+ii+iii+iv, not A+ii+iii+iv; "Total Project Cost (B+C+D+E)" equals C+D+E. The amounts are consistent with each other; the labels name the wrong rows. In the report and in the workbook (four findings, review) | A02 | by hand from the extracted amounts |
| The summary states 6 major bridges, 30 minor bridges and 95 box culverts; Schedule B lists 5, 28 and 36 (review). The summary counts retained structures, and Schedule B lists 56 further culverts for reconstruction under a heading that does not say "box" | K03 | partly: the report states 37 new and 57 reconstructed box culverts, Schedule B lists 36 and 56 |
| Schedule B lists major bridges, minor bridges, box and pipe culverts that the main report does not list one by one (one finding per type, review) | K01 | the report has no such lists |
| The workbook has a toll plaza sheet with 1 foot over bridge; no foot over bridge list was read in Schedule B (review) | A04 | not checked |

Advisories of note: five sheets of the cost workbook hold formulas without
stored values, one of them (`Abs-Toll`) with broken references (`#REF!`); one
measurement sheet carries the title of another project. One drawing file
cannot be parsed for tables by the PDF library; its title blocks are read.

With all models (118 s): the same findings plus six from columns that the
mapper model assigned (one of them wrong: a section length taken from a
"Length (m) LHS" column). 43 of 44 findings go to review.

## What had to change for this package

The first run gave 426 findings, nearly all wrong. The causes were general
and are fixed in the reader and the rules, not by special cases:

- Schedule A describes the existing site. It now has its own document role
  and takes no part in the checks.
- The schedules print each header cell over several lines, split a span over
  three columns ("2" | "x" | "7.0") and title their tables by clause headings
  ("2.9.2 Vehicle Underpasses (VUP)") or by a line such as "B. Minor Bridges
  (Main Carriageway)", sometimes at the foot of the page before.
- Lists in a cost workbook (quantities per station, structure cost summaries)
  use another chainage origin and are not schedules.
- Two rows of one document must not be joined through a row of another.
- Lists of separate stretches (slip roads) are not checked for gaps.
- A report that lists no bridges or culverts one by one gives one finding per
  type, not one per structure.

The earlier reports were rerun after these changes. The blind extraction
score of Part A fell to 0 for one report during the work (a role rule that was
too wide) and was restored; the label files caught it.

# Part A: real reports

Each report was run as its own project (`data/<name>/`), with fallbacks only
and again with all models. The exports are in `out/real/` (not tracked).

| Project | Files | Pages | Tables read | Tables used | Rows used | Records | Rows matched between two tables |
|---|---|---|---|---|---|---|---|
| Dwarka Expressway package 4, draft feasibility report | dpr-1 | 139 | 88 | 23 | 236 | 220 | 83 |
| Bharatmala Lot-5 package 7, final feasibility report | dpr-2 | 240 | 167 | 23 | 602 | 598 | 242 |
| NH-515 section 3, DPR main report and drawings | dpr-4, dpr-3 | 234 | 147 | 12, plus 17 title blocks | 234 | 247 | 27 |
| NH-515 section 2, DPR main report | dpr-5 | 233 | 152 | 14 | 248 | 225 | 38 |

Figures of the run of 14 December. "Tables used" are the tables that passed a
class signature (structure list, road section or cross section schedule,
summary of structures, cost table). The other tables (traffic, soil, surveys,
text boxes) are read and kept as class *other*. `dprcheck eval coverage` lists
the tables that look relevant by caption or header and were not used: 7, 3, 15
and 17 in the four projects. Most of those are outside the checks by content;
limitations.md names the ones that are not.

## What a single report can be checked for

Each of these reports is one PDF. It prints its key tables twice: once in the
executive summary and once in a later chapter. The tool finds such
*counterpart* tables (same title, or the same chainages) and checks that they
agree row for row, that the summary of structures agrees with the lists, that
the cross section schedule is continuous and its lengths equal its chainages,
and that the cost abstract adds up.

## Findings

Fallbacks only. Substantive findings, without the K05 advisories:

| Project | Finding | Rule | Checked against the page |
|---|---|---|---|
| dpr-1 | Subway at Km 23+130: length 90 m in Table 0-10, 100 m in Table 8-13 | C03 | yes, page images of pages 22 and 128 |
| dpr-1 | Subway at Km 23+270: 90 m against 100 m | C03 | yes |
| dpr-1 | Foot over bridge at Km 19+880: 100 m in Table 0-11, 108 m in Table 8-12 | C03 | yes |
| dpr-1 | Foot over bridge at Km 21+680: 100 m against 108 m | C03 | yes |
| dpr-1 | Subway at Km 24+600 in Table 0-10 has no row in Table 8-13 | K01 | yes: the third subway is printed at Km 24+120 there |
| dpr-1 | Subway at Km 24+120 in Table 8-13 has no row in Table 0-10 | K01 | yes, the same difference seen from the other table |
| dpr-1 | Main carriageway section Km 22+345 to Km 24+445 is printed with a length of 100 m; the chainages give 2,100 m. The next row starts at Km 22+445. Printed alike in Table 0-4 and Table 8-1 (two findings) | A05 | from the extracted cells |
| dpr-1 | Section Km 27+630 to Km 27+820 is printed with a length of 150 m; the chainages give 190 m (two findings) | A05 | from the extracted cells |
| dpr-1 | One row of Table 0-8 has no chainage | K04 | not checked |
| dpr-2 | Major bridge at Km 87+437: span 5x33 in Table 1.4, 4x33 in Table 3.4 | C02 | yes for Table 3.4 (page image); Table 1.4 from the extracted cells |
| dpr-2 | The same bridge: total length 165 m against 132 m | C03 | as above |
| dpr-2 | Ten items of the cost abstract differ between Table 1.20 (executive summary) and Table 10.1 (chapter 10), for example Site Clearance 2.39 against 1.97 crore | C06 | from the extracted cells of both tables |
| dpr-2 | Two fly-over rows are at Km 74+698 and 82+331 in Table 1.10 and at Km 74+480 and 82+113 in Table 3.10 (four findings) | K01 | from the extracted cells |
| dpr-2 | *Withdrawn.* An earlier version reported "44 minor bridges stated, 42 listed". Two minor bridges on the service road are in a separate table whose title line had not been read; with it the count is 44 and the finding is gone | K03 | the tool's own error, found on 14 December |
| dpr-2 | The summaries state 2 fly-overs; no row of that type was read (two findings, routed to review) | K03 | the fly-over table is read, but its type column holds the girder type, so the rows carry no structure type |
| dpr-2 | none in the two cross section schedules (Tables 1.2 and 3.2): 175 sections each, the two copies agree row for row, every length equals its chainage difference, and there is no gap or overlap | | |
| nh515-s3 | none. The summary (3 major bridges, 14 minor bridges, 32 box culverts) equals the lists, and the cost abstract of the executive summary equals that of chapter 9 | | |
| dpr-5 | The summary states 24 box culverts; 22 rows are box culverts | K03 | from the extracted cells: 24 culvert rows, of which two are retained slab culverts with no proposed type |
| dpr-5 | "Forest Diversion Cost" is printed as 1,95,46,591 rupees and as 1.69 crore; the rupee figure is 1.95 crore. Printed alike in Table 0.8 and Table 9.2 (two findings) | A06 | yes for Table 0.8: the blind reader typed 1,95,46,591 from the page image; the crore figure from the extracted cells |
| dpr-5 | Three items differ between the cost abstract of the executive summary (Table 0.8) and of chapter 9 (Table 9.2): utility shifting PHE 69,96,425 against 93,01,564, and the GST and supervision lines computed from it | C06 | from the extracted cells |

Counts by rule:

| Project | Fallbacks only (14 December) | All models (13 December) |
|---|---|---|
| dpr-1 | 19: A05 4, C03 4, K01 2, K04 1, K05 8. Auto 10, review 9 | 22: three more from model-mapped columns. Auto 8, review 14 |
| dpr-2 | 28: C02 1, C03 1, C06 10, K01 4, K03 2, K05 10. Auto 16, review 12 | not rerun after the correction above |
| nh515-s3 | 6: K05 6. All in review | the same |
| dpr-5 | 12: A06 2, C06 3, K03 1, K05 6. Auto 6, review 6 | the same substantive findings |

- The K05 advisories are pages that were not read (figures on A3 pages,
  drawings without a text layer) and cells that did not parse (a width printed
  as "Varies from 34 to 52.5 m", a type printed as "VUP/ LVUP/ CUP"). Cells of
  one column are grouped into one advisory.
- With models the substantive findings are the same. The mismatch judge
  (Kev-4B, uncalibrated) classed the consistency mismatches as *real
  conflict*, which is right, with a confidence of about 0.5 to 0.7. That is below
  the auto threshold, so those findings go to the review queue. The mapper
  (Laya) mapped one more column ("Number of lanes"), which added one table and
  three findings in dpr-1 (two empty-field findings and one advisory).
- No finding was reported that turned out wrong when checked. During the work
  several kinds of false finding did appear and were removed by fixing their
  cause (merged cells read as empty, a table page routed as a drawing, rows of
  unrelated tables matched, totals in crores compared with items in rupees).
  The fixes are general, but a new report can bring new layouts.

## Extraction against blind labels: `dprcheck eval blind labels/blind --project <name>`

20 pages were drawn at random (seed 20261213) from the pages that hold a
table which is used or looks relevant, five per project. An independent
reader typed every in-scope table on them from the page images alone: 24
tables on 15 pages, 205 rows, 732 values. Four pages held no in-scope table.

| Project | Rows labelled | Rows found | Values labelled | Identical | Precision | Recall |
|---|---|---|---|---|---|---|
| dpr-1 | 41 | 41 | 123 | 123 | 1.000 | 1.000 |
| dpr-2 | 71 | 71 | 284 | 263 | 0.926 | 0.926 |
| nh515-s3 | 66 | 66 | 220 | 220 | 1.000 | 1.000 |
| dpr-5 | 27 | 27 | 105 | 105 | 1.000 | 1.000 |
| **All** | **205** | **205** | **732** | **711** | **0.971** | **0.971** |

How to read this:

- The 21 values that differ are all `structure_type` in dpr-2 (18 before the tool read the title lines
  of two more tables on 14 December). The tables
  have a column headed "Structure Type" that holds the girder type ("RCC
  Box"), and a caption that names the structure ("Details of VUP"). The
  reader typed the cell; the tool takes the type from the caption and keeps
  the cell as the form of the structure. The cell itself was read as printed
  in all 21 cases.
- The first scoring of dpr-1 gave a recall of 0.55. Two things were behind
  it and both were corrected, so the figures above are not blind for them.
  The scorer looked a cost row up by its item number; it now uses the
  description. And the tool had taken the "Bill no" column (A, B, C) as the
  item number where the reader took "S.No." (about 17 values); it now prefers the
  column that is filled in every row. Amounts and descriptions were
  identical in both scorings.
- The sample covers cost tables (91 rows), road section and cross section
  schedules (92 rows) and structure lists (22 rows). No summary of structures
  fell into it.
- Pages were drawn from those where the tool's table finder found a relevant
  table. A table that pdfplumber does not find at all is outside this sample.

Earlier, 45 rows on four pages were typed by the coding agent itself
(`labels/real/`): 153 of 153 values identical. Those pages were chosen after
the tool had read them, so the blind sample above is the better measure.

## Page router against blind labels

The same reader typed the page type of 40 random pages, ten per project, from
thumbnails.

| | Agreement |
|---|---|
| First run | 28 of 40 |
| After the router was changed to call a ruled page a table only when most of its words are inside the rules (this change was made after seeing the labels) | 32 of 40 |
| The same, with text and table counted as one class | 38 of 40 |

Six of the eight remaining differences are pages with both prose and a
table, which the reader marked as close calls. Both kinds of page go to the
same parser. The other two are a list of drawings printed inside a drawing
frame (labelled table, routed drawing) and a page with prose above a map.
The specification asks for 27 of 30; on the strict count the router does not
reach that on these reports.

## Seeded errors on real records: `dprcheck eval seeded`

Fallback matcher, one error at a time in a copy of the store. Measured before
the cross section schedules were added to the tables in use: dpr-1 74 of 74
detected, dpr-2 77 of 78. The miss was a table of two rows that had been
recognised as a counterpart by its chainages; with one of the two chainages
changed, the two tables no longer count as the same list, so nothing compares
them.

## Speed on a real report

dpr-2, 240 pages, fallbacks only: 20.4 s in the stages, about 700 pages per
minute. The native parser takes 18.5 s of that (760 pages per minute); every
other stage is under 2 s. With all models the first run took 45 s of wall
time including model loading; a rerun from the cache spends the same 20 s in
the stages.

# Part B: the synthetic package

## The synthetic package

| Document | Pages | Content |
|---|---|---|
| Schedule B (PDF) | 6 | prose, a ruled structure schedule over two pages (34 rows), a road section schedule, one scanned table sheet, one blank page |
| Main report chapter 5 (PDF) | 7 | prose, a summary count table, a structure list framed by horizontal rules only (38 rows over two pages), a lane table, a photo page, a map page |
| Drawings volume (PDF) | 17 | a drawing list and 16 A1 drawing sheets with title blocks; the last two sheets are scans without a text layer |
| BOQ (XLSX) | 2 sheets | 13 items, two subtotals |

The report prints the same values in other notations (`Km 12.450` for `12+450`,
`3 X 20.0 m` for `3 x 20.0`, `MNB` for Minor Bridge, widths in millimetres), so
that a notation difference is never reported as a conflict.

## Four measurements, each with one command

### 1. Extraction: `dprcheck eval extraction`

50 labelled rows (274 values) of the two structure tables.

| Attribute | Labelled | Stored | Correct | Precision | Recall |
|---|---|---|---|---|---|
| chainage_m | 50 | 50 | 50 | 1.000 | 1.000 |
| structure_type | 50 | 50 | 50 | 1.000 | 1.000 |
| span_arrangement | 49 | 49 | 49 | 1.000 | 1.000 |
| total_length_m | 50 | 50 | 50 | 1.000 | 1.000 |
| deck_width_m | 50 | 50 | 50 | 1.000 | 1.000 |
| remarks | 25 | 25 | 25 | 1.000 | 1.000 |
| **All** | 274 | 274 | 274 | 1.000 | 1.000 |

Row counts equal the printed counts for both schedule tables (34 and 38), and
no cell is merged with its neighbour. These tables are clean, machine written
PDF tables; the specification asks for at least 0.90 on the real sample.

Title blocks (drawing number correct):

| Reader | Correct |
|---|---|
| Text layer (14 drawings) | 14 of 14 |
| GLM-OCR (2 scanned drawings) | 2 of 2 |
| Fallback run, no OCR | 14 of 16; the two scans are reported as unread |

The scanned schedule sheet (4 rows, 7 columns) was read by GLM-OCR with every
cell right; its four culverts then matched the report.

### 2. Page router: `dprcheck eval router`

30 labelled pages.

| Method | Agreement |
|---|---|
| Heuristics only | 29 of 30 |
| Heuristics, then Mirage on scans and unclear pages | 29 of 30 |

The miss is the map page, routed as photo. Mirage was asked about 3 pages. It
confirmed the scanned table (0.94). It called the photo page and the map page
*text* at 0.58 and 0.57; a vision answer below `vision_min_conf` (0.80) does
not replace the heuristic guess, so both pages kept their low confidence guess
and were reported as unread under K05. With the threshold at 0 the agreement
drops to 28 of 30. **On these pages Mirage adds nothing to the heuristics for
the page type.** Its text boxes do locate title blocks on scanned drawings.

### 3. Decisions and calibration: `dprcheck eval decisions`, `dprcheck calibrate`

Constructed items: 104 pairs for the same-structure question, 56 items for the
mismatch class, 34 column headers. Each set is split in two halves with a fixed
seed. One temperature is fitted on the first half. Accuracy and expected
calibration error (ECE, 10 bins) are reported on the second half.

| Question | Model | Accuracy | ECE before | ECE after | Temperature |
|---|---|---|---|---|---|
| same_structure (52 test items) | **Kev-4B** | 0.962 | 0.152 | 0.048 | 0.512 |
| | Kev-0.8B | 0.981 | 0.196 | 0.074 | 0.402 |
| | Laya typed-decisions | 0.462 | 0.239 | 0.062 | 8.470 |
| | Laya vega-4b | 0.654 | 0.210 | 0.186 | 1.761 |
| | fallback: RapidFuzz, fixed threshold | 0.817 (all 104) | | | |
| mismatch_class (28 test items) | **Kev-4B** | 0.750 | 0.202 | 0.161 | 0.322 |
| | Kev-0.8B | 0.571 | 0.231 | 0.264 | 0.305 |
| | Laya typed-decisions | 0.429 | 0.233 | 0.143 | 2.506 |
| | Laya vega-4b | 0.286 | 0.277 | 0.086 | 2.575 |
| | fallback: parsers and normalisers only | 0.679 (all 56) | | | |
| column_field (17 test items) | Kev-4B | 0.824 | 0.206 | 0.146 | 0.667 |
| | Kev-0.8B | 0.706 | 0.238 | 0.157 | 0.959 |
| | **Laya typed-decisions** | 0.882 | 0.244 | 0.209 | 0.707 |
| | Laya vega-4b | 0.882 | 0.173 | 0.198 | 1.145 |

Bold marks the model that the pipeline uses for that question.

What these numbers do and do not say:

- The test halves hold 17 to 52 items. One item is 2 to 6 points of accuracy.
  Differences of that size between two models are noise.
- All models are used zero-shot. Nothing was trained or fine-tuned.
- Kev is clearly better than Laya on the same-structure question and Laya is
  near chance on it. Both Laya checkpoints are weak on the mismatch class.
- **The specification names Laya for the mismatch judge. The pipeline uses
  Kev-4B instead**, because of the rows above. `model_roles` in
  `settings.yaml` switches it back in one line.
- The mismatch judge is the weakest model step (0.75 at best). The pipeline is
  built so that this costs review time and not correctness: a mismatch is
  dropped or downgraded only on a confident answer, and anything else stays a
  finding in the review queue.
- The temperature fit lowers the calibration error for the model in use on two
  of three questions. It does not for Laya on column_field at this sample size
  (17 items).
- The small-to-large Kev cascade gave the same answers as Kev-4B alone: the
  small model was confident enough to answer by itself on 16 of 104 pairs and
  on none of the 56 mismatch items.

### 4. Seeded errors: `dprcheck eval seeded`

One error at a time is injected at the fact level into a copy of the store.
The matcher and the rules are rerun. An error counts as detected when a new
mismatch appears. This measures the rules and the matcher. It does not measure
extraction.

| Error | Expected rule | Injected | Detected (fallback matcher) | Detected (Kev matcher) | By the expected rule (fallback / Kev) |
|---|---|---|---|---|---|
| Swapped digits in a chainage | C04 or K01/K02 | 20 | 20 | 20 | 20 / 20 |
| Changed span count | C02 | 20 | 20 | 20 | 20 / 19 |
| Changed deck width | C03 | 20 | 20 | 20 | 20 / 20 |
| Deleted row | K01/K02 | 20 | 20 | 20 | 20 / 20 |
| Changed summary count | K03 | 10 | 10 | 10 | 10 / 10 |
| Changed BOQ amount | A01 | 13 | 13 | 13 | 13 / 13 |
| Changed BOQ subtotal | A02 | 2 | 2 | 2 | 2 / 2 |
| **All** | | 105 | 105 | 105 | |

Every injected error is larger than the tolerances of `rules.yaml`, and the
records around it are clean, so a full score is expected here. It shows that
the rule logic and the matcher do not lose an error. One changed span count
was caught by K02 instead of C02 with the Kev matcher: the model no longer
took the two rows for the same structure, so the finding became "structure
missing from the schedule".

### Planted errors, end to end: `dprcheck eval planted`

Synthetic package only. 21 errors are planted in the documents themselves, so
this run covers reading, extraction, matching, rules, judge and gate together.

| Run | Planted errors found | Wrongly reported | Findings | Auto | Review |
|---|---|---|---|---|---|
| Fallbacks only | 21 of 21 | 0 | 35 | 29 | 6 |
| All models, temperatures fitted on the constructed items | 20 of 20 | 0 | 28 | 21 | 7 |
| All models, uncalibrated (as shipped) | 20 of 20 | 0 | 28 | 16 | 12 |

- The must-not case (33.30 m against 33, a rounding difference) is dropped
  and logged in both runs.
- Fallback run: the type conflict between the schedule and a drawing title is
  found as K02 instead of C01, because the fuzzy matcher does not merge the
  two records. The scanned schedule sheet is unread (K05), and its four
  culverts are therefore reported as missing from the schedules (4 K02). Those
  four findings are a consequence of the unread page, which the report states.
- Model run: the scanned sheet and the two scanned drawings are read, so those
  findings disappear and the planted "unread page" case no longer applies
  (20 planted errors). The type conflict is found as C01.
- Findings beyond the plants (8 and 6) are consequences of the plants: the
  summary table disagrees with the report's own list after a type was changed,
  the BOQ count disagrees with the schedule once the scanned culverts are read,
  the road section overlap produces a second lane conflict, and the photo and
  map pages are reported as unconfirmed. None is a false alarm.

## Speed: `dprcheck eval speed`

Pages per minute for each stage, from the stage log of a run. 32 pages.

| Stage | Pages counted | Fallbacks only | All models, empty cache |
|---|---|---|---|
| Page router | 30 PDF pages | 19,000 (1,400 on a first run, when scans are rendered) | 1,485 |
| Native parser | 10 text and table pages | 2,200 | 2,530 |
| Sheet reader | 2 sheets | 11,000 | 12,000 |
| Title blocks | 16 drawing pages | 36,000 | **52** |
| Scanned tables | 1 page | not read | **25** |
| Extraction | pages read | 61,000 | 63,000 |
| Matcher | pages read | 199,000 | 3,600 |
| Rules, judge, gate | pages read | 40,000 | 3,000 |
| **Whole pipeline** | 32 | **about 4,000** (0.5 s) | **81** (23.7 s) |

- The package is small, so the fast stages are dominated by fixed costs.
  Treat the figures as orders of magnitude.
- With models, the time goes to the two scanned drawings (Mirage reads each A1
  sheet in tiles, about 10 s, and GLM-OCR reads the title block, about 2.5 s)
  and to the scanned table (about 2.5 s). Model loading is not included
  (Kev server about 7 s, GLM-OCR 3 to 5 s, Laya about 3 s).
- Per computed call: GLM-OCR 2.6 s, Mirage 2.5 s, Kev 35 ms, Laya 23 ms.
- Every model output is cached on disk. A rerun of the model pipeline on
  unchanged files spends 0.75 s in the stages (about 2,600 pages per minute),
  plus the model loading.

## Unit tests

`pytest` runs 163 tests on invented values with no model and no DPR file:
parsers and normalisers (84), rules (18), matcher (9), gate, calibration and
judge (15), layouts met in real reports and in the hackathon package (36), the
project functions of the graphical interface (1).

## Getting unbiased numbers

1. Type the label files of `labels/README.md` by hand from pages chosen
   before looking at the tool's output: 30 to 50 schedule rows, 30 pages, 10
   title blocks, about 100 pairs, about 50 mismatches.
2. `dprcheck eval extraction`, `dprcheck eval router`, `dprcheck eval decisions`,
   `dprcheck eval seeded`, `dprcheck eval speed`.
3. `dprcheck calibrate` to fit the temperatures on the hand labels, then run again.
4. Replace the tables of Part A with the printed numbers.

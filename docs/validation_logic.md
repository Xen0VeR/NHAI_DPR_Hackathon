# Validation logic

Every finding comes from one rule below. A rule is a pure function from the
store and the configuration to a list of raw mismatches (`rules/`). A rule never
calls a model. Tolerances, required fields and severities come from
`config/rules.yaml`. **All numbers in that file are placeholders until the team
confirms them.** Severities are defaults for a highway engineer to review.

## Parsers and normalisers

Rules compare normalised values. The parsers (`extract/parsers.py`) are plain
functions with unit tests. A parser never guesses: text it cannot read gives a
parse failure and the cell is reported under K05.

| Value | Accepted forms | Normalised to |
|---|---|---|
| Chainage | `12+450`, `Km 12+450`, `Km 12.450`, `12/450`, `CH 12450`; a range as two chainages | metres |
| Span arrangement | `3 x 20`, `3 X 20.0 m`, `1 x 30 + 2 x 20`, `45.5 + 47.5 + 44.8`, `1 x 6.0 x 4.0`, `2 x 1200 mm dia`, `4 m` | list of count and length in metres (and height for a box opening); equal neighbours merged; equal only when the lists match in the same order |
| Length, width | metres and millimetres, unit from the cell or from the column header; a width per carriageway `2 x 12.5` | metres (12.5 m each) |
| Structure type | exact alias, or the longest alias found as whole words. Else the type named by the table caption ("Details of Minor Bridges Proposed"). Else a shape word in a culvert table ("Box") | canonical type of `vocabulary.yaml`. No fuzzy match: Major and Minor must never be confused |
| Lane configuration | `4L`, `four lane`, `4 lane divided` | `4L` (the number of lanes) |
| Money, quantity | Indian separators, `Rs.`, `/-`, lakh and crore | number as printed. A scale word in a header or a total label is noted and never applied to the stored value |
| Count | whole numbers; `NIL` | number; `NIL` is 0 |

Decisions that the parsers make and that the team should confirm:
a bare decimal in a chainage column is read as kilometres and a bare whole
number as metres; a lone number in a span column (`20.0`) is not read as
`1 x 20` and is reported as unparsed, but with its unit (`4 m`) it is one span;
a chainage broken by a line wrap (`63+90 4`) is joined; a location text
("Km 23+130 of the expressway") gives its chainage when it states exactly one.

## Which tables are used

A table is used only when it passes the *signature* of a class: it carries
the columns of that class and their cells can be read (`extract/tables.py`).

| Class | Columns needed |
|---|---|
| Structure list | a chainage column, and a span column or a structure type column whose cells are types, or a caption that names structures |
| Road section list | a chainage range (from and to, or one range column) and a lane, carriageway width or cross section type (TCS) column |
| Summary of structures | a structure type column and a count column, and no chainage column |
| Cost table | a description column and an amount column |
| Drawing list | a drawing number column and a title column |

A header is matched against the alias table of `vocabulary.yaml`. Modifier
words are ignored ("Proposed Span Arrangement", "Design Chainage"), spaces are
ignored for a header broken by a line wrap, and a cut off header is completed.
**A column or a table about the existing asset is not used**: the checks
compare what is proposed.

## Document roles

Each document of a package has a role, taken from its file name or chosen at
upload: technical schedule, report, drawing, BOQ, existing site, other.

- **Technical schedule against report and drawings** is the comparison of
  rules K01 and K02 and of the consistency rules between documents.
- **Existing site** (Schedule A of a concession agreement, an inventory) is
  read and shown, and takes no part in the checks: it describes the road as it
  is today, and the checks compare what is proposed.
- **BOQ and other workbooks** supply cost tables. A list with chainages in a
  workbook (quantities per station, structure cost summaries) is not a
  schedule and is not matched: such lists often use another chainage origin.

A title is taken for a table from a numbered caption ("Table 6-9 ..."), from a
clause heading directly above it ("2.9.2 Vehicle Underpasses (VUP)", also at
the foot of the page before), or from a short title line that names structures
("B. Minor Bridges (Main Carriageway)"). The title gives the rows their
structure type when no column does.

## One document that prints a table twice

A report usually prints its key tables in the executive summary and again in
a later chapter. Two tables of the same class are *counterparts* when they
carry the same title (table number and plural endings ignored), or when they
are structure lists or road section lists and at least 60 % of the rows of the
longer one have a row of the other within 10 m. Counterpart tables must agree
row for row:

- rows at the same chainage are the same row, and rules C01 to C04 compare them;
- a row that the other table does not have is reported under K01;
- matched road sections are compared under C05 (lanes, width, cross section type);
- two summaries of structures are compared count by count under K03;
- two cost tables are compared item by item under C06.

Tables of one document that are not counterparts are never matched: a row in
a list for the main carriageway and a row in a list for the service road are
different objects even when type and chainage agree.

## Rule catalogue

### Consistency (mandatory)

These compare one matched entity in two documents. The lead value is the
technical schedule when it states the attribute. Each other document is
compared once. The raw mismatch goes to the mismatch judge.

| ID | Check | Fires when | Severity |
|---|---|---|---|
| C01 | Structure type of one entity differs between two documents | canonical types differ | Critical |
| C02 | Span arrangement differs | span lists differ in count, length or order | Critical |
| C03 | Total length or deck width differs | difference above `length_m` or `width_m` | Major |
| C04 | Chainage of one matched entity differs | difference above `chainage_report_m` | Major |
| C05 | Lane configuration, carriageway width or cross section type differs for overlapping road sections | sections of two documents overlap by at least `section_min_overlap_m` and the lane count differs, or the width differs above `width_m`. Inside one document: matched rows of counterpart tables only, where the cross section type is compared as well | Major |
| C06 | *Added during the build.* The amount of one BOQ item differs between two tables | the same item (item number, then description) in two documents or in two counterpart cost tables, relative difference above `amount_relative` | Major |

### Completeness (mandatory)

These become findings directly.

| ID | Check | Fires when | Severity |
|---|---|---|---|
| K01 | A structure in a technical schedule has no match in the report or the drawings | the entity holds schedule records only. Silent when no report or drawing was read. When the report and the drawings list no structure of that type at all, the structures of the type are reported in one finding, to review. Also: a row of one table has no row in the table that carries the same numbered caption | Major |
| K02 | A structure in the report or the drawings has no match in any technical schedule | the entity holds no schedule record. Silent when no schedule was read | Major |
| K03 | A count in a summary table differs from the number of listed rows of that type | compared with the structures of the summary's own document and of every technical schedule; a structure listed in two counterpart tables counts once. When no row of the type was read at all, the finding goes to review. Also: two counterpart summaries state different counts | Major |
| K04 | A required field of a schedule row is empty | the table has a column for the field and the cell is empty (fields in `required_fields`) | Minor |
| K05 | A page is unread, a cell failed to parse or a value looks misread | page status unread; parse flag set (the cells of one column of a table are grouped into one finding); or the judge classed a mismatch as a likely extraction error | Advisory |
| K06 | Road section ranges overlap, leave a gap or exceed the project length | within one table of a technical schedule, or one whose caption says it is a schedule of road sections: overlap of at least `section_min_overlap_m`, gap above `section_gap_m`, end before start, or end beyond `project_length_m` (skipped while that value is empty). A list of separate stretches (slip roads), in which most rows do not join, is not checked | Major |

### Arithmetic (stretch, built)

| ID | Check | Fires when | Severity |
|---|---|---|---|
| A01 | Quantity times rate differs from the amount | relative difference above `amount_relative` | Major |
| A02 | A subtotal or total differs from the sum of its items | a row labelled as a total fits none of the plain readings: the items since the last subtotal, the subtotals above it, both together, or all items above it. A line that equals the sum of the lines above it counts as a subtotal. A total printed in crores over items in rupees is accepted. "Per km" and percentage rows are skipped. A total whose label names its rows ("Total (B+C+D+E)") is checked against exactly those rows, to review. A total that follows lines computed from other lines ("GST @ 18% on 6") is otherwise not checked. In a nested table the finding goes to review | Major |
| A03 | Two BOQ items share the same description and unit | within one table | Minor |
| A04 | The number of structures of a type in the BOQ differs from the schedule | an item with a counting unit whose description names one structure type, against the schedule rows of that type | Major |
| A05 | *Added during the build.* The length printed for a road section differs from its end chainage minus its start chainage | difference above `section_length_m` | Minor |
| A06 | *Added during the build.* A row prints its amount in rupees and again in crores or lakhs, and the two differ | beyond the rounding of the printed crore figure and beyond `amount_relative` | Minor |

### Code limits (stretch, mechanism built, no limits loaded)

| ID | Check | Severity |
|---|---|---|
| L01+ | A design value breaks a limit of `config/code_limits.yaml` | from the file |

Limits from IRC codes and MoRTH requirements are data. Each entry names the
attribute, an optional filter, the operator, the limit, the unit, the code and
year, the clause, the severity and the action. **The file is empty and the L
rules are disabled until a highway engineer writes and checks the entries
against the current edition of the code.** Nothing in the code holds a limit.

## From mismatch to finding

1. **Rules** produce raw mismatches with the facts involved.
2. **Judge** (consistency rules only). A normaliser drops a rounding
   difference: the two values were printed at different precisions and differ
   by no more than half a unit of the coarser one (33.30 m against 33). The
   judge model then chooses real conflict, format variant, rounding or
   extraction error. A confident format variant or rounding answer drops the
   mismatch and logs it. A confident extraction error turns it into an Advisory
   K05. Anything less than confident keeps the finding and routes it to review.
3. **Gate** routes the finding to auto or review (see architecture.md).
4. **Template** fills the text from `config/templates.yaml`. A value that the
   sources do not state is printed as "(not stated)".

## What a finding shows

Finding number, rule identifier and name; severity; the entity (structure type
and chainage); value A and value B, each with document, page and table or
drawing reference; the requirement relied upon; the suggested compliance
action; the route and the lowest model confidence behind it; the fixed label
*Machine generated. Pending officer review.*

The requirement of a C, K or A rule is the plain statement of the check. Only
an L rule cites a code clause, and that text comes from the limits file.

## Honesty of output

- No stage fills a missing value with a guess.
- Unread pages, failed parses and abstentions are counted and shown (K05, the
  Summary view, the second sheet of the export).
- Mismatches that the judge dropped are listed on the fourth sheet of the export.
- A finding built on a fuzzy match below the fixed threshold, or on an uncertain model answer, is routed to review.
- Reports carry the word *uncalibrated* until temperatures are fitted on labels.

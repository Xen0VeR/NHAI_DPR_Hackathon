# Limitations and further development

## The main limitations

1. **The hackathon sample package (NH-753B) was run for the first time a few
   hours before the deadline.** The schedule-against-report rules, the cross
   section schedule comparison and the BOQ arithmetic ran on it (accuracy.md,
   Part A0). Its main findings were checked against the pages. Nothing in it
   is labelled, so there is no extraction score for it, and the reader was
   changed in several places on the same night. Expect rough edges.
2. **In NH-753B much is still not compared.** The main report lists no bridges
   or culverts one by one, so those are reported once per type. The structure
   lists of the cost workbook use another chainage origin and are left out.
   The drawings (plan and profile, road furniture, cross sections) name no
   structure in their title blocks, so no drawing takes part in a check.
   Schedules C and D hold no table the checks use. 92 tables look relevant by
   caption or header and are not used; most are measurement sheets.
3. **Not every relevant table is used.** `dprcheck eval coverage` lists the
   tables that look relevant by caption or header and did not pass a class
   signature: 6, 2, 14 and 14 tables in the four projects, against 21, 23, 12
   and 14 that are used. Most of the unused ones are outside the checks by
   content (traffic survey schedules, built-up stretches, RE walls, design
   service volumes). Some are in scope and not read: a culvert table whose
   header row is broken, a list of interchanges whose type column is not a
   structure type, small cost summaries.
4. **The labels are not human labels.** Extraction was scored against 732
   values on 15 randomly drawn pages that an independent reader typed from the
   page images alone, without access to the tool's output. That reader is an
   AI model, not a person, and one column choice of the tool was changed after
   its labels showed a disagreement (which of two number columns is the item
   number). The decision questions have no labels from real reports, so the
   shipped settings are uncalibrated. The review screen now records the
   officer's reason for a rejection, and `dprcheck labels` turns the decisions
   into label files: calibration needs about 50 reviewed findings.
5. **The router agrees with the blind page types on 32 of 40 pages.** Six of
   the eight differences are pages with both prose and a table, where the label
   itself is a close call. Text and table pages go to the same reader, so this
   does not change what is extracted.
6. **The vocabulary was extended from these five reports.** Another consultant
   will use other header wordings. An unknown header is visible as an unmapped
   column and an unclassified table, not as a wrong value.
7. **Every tolerance and severity is a placeholder, and no code limit is
   loaded.** `dprcheck config-review` writes a sign-off workbook that lists
   each value for a highway engineer to confirm.

## Open items that only the team can close

| # | Item | Effect while open |
|---|---|---|
| 1 | The role of each document | roles are guessed from file names (Schedule A is taken as the existing site, Schedule B to D as technical schedules). Check them in the upload screen |
| 2 | Which two schedule tables, which report chapter and which drawings form the demonstration path | the demonstration can be given today on the reports in `Dpr_reports/` (internal consistency) |
| 4 | Structure types and header aliases | `vocabulary.yaml` now holds the wordings of the five reports. Review the added types: subway, foot over bridge, SVUP, slab culvert, elevated structure, interchange, viaduct, and the general types culvert and underpass |
| 5 | Confirmed tolerances, required fields and severities | every number in `rules.yaml` is a placeholder. Severities need a highway engineer's review. Three rules were added during the build: C06 (BOQ amount differs between two tables, Major), A05 (section length against its chainages, Minor) and A06 (amount in rupees against crores, Minor). `out/config_review.xlsx` is the sign-off sheet |
| 6 | Entries for `code_limits.yaml` from a highway engineer | the file is empty and the L rules are disabled. Nothing was filled from memory |
| 7 | Hand typed label files, and reviewed findings | accuracy on real pages rests on labels typed by an AI reader from page images; the shipped settings are uncalibrated until about 50 findings are accepted or rejected in the review screen |

`project_length_m` in `rules.yaml` is empty, so K06 does not check the end of
the project.

## Model adapters: what was built and what differs from the specification

All four models are installed, run locally and offline, and are wired in.
None was dropped. Fallbacks remain in place for a machine without them.

| Model | State | Differences and limits |
|---|---|---|
| **Kev** (matcher, judge) | Works. Local server on 127.0.0.1, started by the adapter. Default weights `kev-4b` (15 GB of GPU memory); `kev-0.8b` (4.5 GB) by one setting | Has no abstain signal, so "no model step abstained" never triggers for it. Its probabilities already include a shipped temperature. Needs its own environment (`.venvs/kev`) because it pins an older torch. Used zero-shot |
| **Laya** (mapper) | Works in process. Checkpoint `typed-decisions` | The package holds two engines. The checkpoint named in the specification returns probabilities only: no abstain flag, no conformal set, no off-distribution flag. Those exist only on the `vega` engine. Near chance on the same-structure question and weak on the mismatch class on the constructed items, so it is used for the table class and column mapping only. Its shipped temperature is invalid for more than 10 options (the package clamps it), which applies to the column question |
| **GLM-OCR** (ocr) | Works on the GPU through `transformers`, in a worker process | The `glmocr` SDK is not used: its packaged default sends pages to a hosted API. The extraction mode is not a schema reader: it matches keys against labels printed on the page, so the adapter passes the printed labels of `vocabulary.yaml` and keeps a value only when it also occurs in the page text. A field without a printed label comes back empty. Its confidence is not calibrated (wrong fields were seen at 0.99), so **every finding built on an OCR value is routed to review**. Gives no cell boxes: the review screen shows the whole page for an OCR value |
| **Mirage** (vision) | Works on the CPU, in process | Page type is unreliable on document pages (see accuracy.md): a vision answer below 0.80 does not replace the heuristic guess. Text boxes locate a title block on a scanned A1 sheet when the sheet is read in tiles (about 10 s per sheet). Latin script only. The package can send usage telemetry; the adapter switches it off and never lets the package go online |
| **PP-StructureV3** (second ocr) | Works on the CPU in its own environment (`.venvs/paddle`) | 16 to 18 s per page. Text errors on symbols and spacing. The registry uses it only when GLM-OCR cannot load, not as a retry for a page that GLM-OCR read badly |
| **Kev cascade** (stretch) | Built (`models/cascade.py`), not the default | Same answers as Kev-4B alone on the constructed items, for twice the servers |

Deviation from the specification: the mismatch judge is Kev, not Laya
(`model_roles` in `settings.yaml`). Reason and numbers are in accuracy.md.

Docling, named as the fallback of the native parser, was not built: the
native parser did not fail on the pages available. `--no-models` gives the
pure fallback pipeline.

## Known technical limits

**Reading**
- Only tables that pdfplumber can find by ruled lines, or that are framed by
  horizontal rules, are read natively. A table without any rule is read only
  when the whole page is routed as a table, and less reliably.
- A table class is accepted only when the table carries the columns of that
  class and their cells can be read. This keeps look-alike tables out, and it
  also drops a real schedule whose header row is broken or missing.
- A sub-heading row inside a table ("Major Bridges") is skipped. The type of a
  structure is taken from its cell, else from the table caption, else from a
  shape word ("Box"). A table whose caption names two types ("Fly-Over /
  Interchange") gives its rows no type.
- A table about the existing asset (the word "existing" in its caption or in a
  column header) is not checked. Only the proposal is compared.
- A header over three or more rows is not combined. A header of two rows is.
- Cells merged over several rows are carried down, also across a page break.
  A cell merged over several columns stays in its first column.
- Thin spacer columns around cells are removed by rebuilding the columns from
  the cell boxes. This was needed for one of the five reports and is applied
  only when such columns exist.
- A normal sized page with many drawn lines can be a densely ruled table or a
  figure. The router calls it a drawing only below 0.15 words per drawn path;
  the native parser still looks for tables on it.
- Rotated pages are handled (tested on a rotated schedule page and a rotated
  drawing sheet). Skewed scans depend on the OCR model.
- A scanned page is read as one table by the OCR model: the largest table on
  the page. Its caption is not read, so the table class comes from the header.
- Formula cells of a workbook are read from the cached values. A workbook that
  was never opened in a spreadsheet program has none; such cells are reported
  as unparsed.
- Prose is stored but not mined: a structure that is described only in running
  text is not extracted. In one report the text says "44 minor bridges" next
  to a list of 42; the tool compares the summary table, not that sentence.
- Drawing bodies are never read. Only title blocks and drawing lists are. The
  17 drawings of the real drawings volume are road work sheets whose titles
  name no structure, so they take part in no check.
- The title block is looked for at the bottom right, then on the whole page.
  The chainage and the type of a drawing come from its title, and only when the
  title states them explicitly.

**Parsing**
- A lone number in a span column (`20.0`) is not read as `1 x 20`. With its
  unit (`4 m`) it is read as one span.
- A width printed per carriageway (`2 x 12.5`) is read as 12.5 m each. A width
  such as `LHS-12.5 RHS-14.5` or `Varies from 34 to 52.5 m` is not parsed.
- The lane configuration is reduced to the number of lanes. "Divided" and
  "with paved shoulder" are not compared.
- A bare decimal in a chainage column is read as kilometres, a bare whole
  number as metres.
- A chainage broken by a line wrap (`63+90 4`) is joined. A location text gives
  a chainage only when it states exactly one in an explicit form.
- An amount is kept as printed. A scale word ("in crores") in a header or a
  total label is noted, not applied, because one of the reports prints rupees
  under a header that says crores.

**Matching and rules**
- Structures are matched by chainage first. Two documents that use different
  chainage systems (existing against design) will not match, and K01 and K02
  will fire for every structure. A chainage equation is not supported.
- A record without a chainage is never matched.
- Inside one document only *counterpart* tables are compared: tables with the
  same title, or structure tables in which at least 60 % of the rows of the
  longer table have a row of the other within 10 m. Two tables that repeat a
  list under different titles and with few common chainages are not compared.
  A list of two or three rows is recognised by its chainages only while most
  of them agree.
- In counterpart tables two rows at the same chainage are taken as the same
  row. A row that is missing from the other table is reported once from each
  side when the chainage differs (a subway at Km 24+600 in one table and at
  Km 24+120 in the other gives two K01 findings, not one chainage conflict).
- K01 treats "report or drawings" as one set: a schedule structure that is in
  the report but has no drawing is not reported.
- K03 counts structures by canonical type. A structure whose type was not
  recognised is not counted, so a summary count can appear too high. When no
  row of a type was read at all, the finding goes to review.
- K06 is applied to a technical schedule, or to a table whose caption says it
  is a schedule of road sections or of cross sections. A table that lists
  several carriageways or links in one grid is not checked for overlaps.
  C05 inside one document compares only matched rows of counterpart tables.
- A02 infers the structure of a nested cost abstract (a line that equals the
  sum of the lines above it is taken as a subtotal). A total that fits no
  plain reading is reported, in a nested table to review. A total that follows
  lines computed from other lines (a percentage of another line) is not checked. A total that is
  repeated in another table under a different label is not compared (in one
  report two tables give the civil cost as 1,139.08 and 1,139.79 crore).
- C06 compares amounts of the same item in two cost tables. Quantities and
  rates are not compared across tables.
- Each finding compares two tables or documents. A three-way disagreement
  gives two findings.

**Confidence**
- The shipped settings are **uncalibrated** (temperature 1). The calibration
  shown in the sample outputs was fitted on constructed items and is marked so.
- The page type and the table class have no label files, so their temperature
  stays 1.
- Heuristic confidences of the router are rule strengths, not probabilities.

**Scale**
- Stages run one after the other in one process. A DPR of several thousand
  pages needs the readers to run per document in parallel; the store and the
  cache already allow it.
- The review screen loads one run into memory.

## Further development

1. Run on the hackathon sample package with its technical schedules; type the
   label files by hand; fit the temperatures; replace Part A of accuracy.md.
2. Code limits: a highway engineer writes `code_limits.yaml`; the L rules then
   cite code and clause.
3. Structure type from a sub-heading row, and from a caption that names two types.
4. Chainage equations between existing and design chainage.
5. A second look by a second reader when the first reader is unsure, and cell
   boxes for OCR values.
6. Comparison of two submissions of the same DPR: which findings were closed.
7. Fine tuning of the judge on labelled mismatches from real DPRs (out of
   scope for the hackathon by the specification).

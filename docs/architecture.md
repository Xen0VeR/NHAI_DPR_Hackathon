# Architecture

DPR Validation Assistant checks one Detailed Project Report (DPR) package for
errors in its technical schedules and for contradictions between documents.
It reads the PDF and spreadsheet files, stores every value with its source
reference, matches the same structure across documents, runs rules in plain
code and shows the findings to the reviewing officer.

## Design principles

1. **Provenance first.** No value enters the store without a document, a page
   and a table or drawing reference. `Store.add_fact` refuses a fact without them.
2. **Models perceive and judge. Code checks.** A model reads a page or answers
   one narrow typed question. Every finding comes from a rule in plain code and
   its text comes from a template. No generative model writes text for the officer.
3. **Calibrated confidence.** Every model answer carries a probability. One
   temperature per question type is fitted on labelled data. A low confidence
   sends the finding to the officer queue. Without labels the temperature is 1
   and every report carries the word *uncalibrated*.
4. **Fully local.** All models run on this machine. The command line sets
   `HF_HUB_OFFLINE=1`; model servers bind to 127.0.0.1. No page leaves the machine.

Two engineering rules follow. Every model output is cached on disk under a hash
of its input (`cache/<model>/…`), so a rerun is free and repeatable. Every stage
reads from and writes to the store, so any stage can be rerun alone.

## Pipeline

```
DPR package: reports, schedules, drawings, BOQ
        |
 1  Page router            heuristics, then the vision model on unclear pages
        |
 2a Native parser   2b OCR model          2c Sheet reader
    PyMuPDF,           scanned tables,       pandas, openpyxl
    pdfplumber         title blocks
        |
 3  Schema extraction      table class, column mapping, parsers, typed records
        |
 4  Fact store             SQLite, one fact per attribute value with its source
        |
 5  Entity matcher  ->  6  Rule engine  ->  7  Mismatch judge
    blocking, exact,       Python rules,        normalisers in code,
    then a yes/no model    YAML thresholds      then a single choice model
        |
 8  Confidence gate        auto or review
        |
 9  Review screen and export   Streamlit, XLSX, PDF
```

| Stage | Module | Primary method | Fallback |
|---|---|---|---|
| 1 Page router | `ingest/router.py` | Heuristics, then the vision model on scans and unclear pages | Heuristics only |
| 2a Native parser | `readers/native.py` | pdfplumber line settings, then text settings; joins tables across pages | none built (Docling named in the spec, not needed so far) |
| 2b OCR | `readers/ocr.py`, `readers/titleblock.py` | OCR model in table mode and schema mode | Second OCR adapter, else the page is marked unread |
| 2c Sheet reader | `readers/sheets.py` | pandas with openpyxl | none |
| 3 Schema extraction | `extract/` | Caption and header keywords, alias table, then the mapper model | Alias table with fuzzy match |
| 4 Fact store | `store/` | SQLite | none |
| 5 Entity matcher | `match/` | Blocking and exact match in code, then the matcher model | RapidFuzz token score with a fixed threshold |
| 6 Rule engine | `rules/` | Python rules with YAML thresholds | none |
| 7 Mismatch judge | `judge/mismatch.py` | Normalisers in code, then the judge model | Normalisers in code only |
| 8 Confidence gate | `gate/` | Calibrated thresholds | Fixed thresholds, report marked uncalibrated |
| 9 Review screen | `ui/app.py`, `report/` | Streamlit | Spreadsheet and PDF export |

The pipeline is complete on the fallbacks alone (`dprcheck --no-models run …`).
Each model was added afterwards behind its adapter.

## Stage notes

**Page router.** For every PDF page the router counts characters, words, images,
vector paths and ruled lines and reads the page size. A page with a text layer
and ruled lines or aligned columns is a table. A page with a text layer and
running prose is text. A page larger than A3 or with a high path count is a
drawing. A page with no text layer and one image covering most of the area is a
scan. A scan or an unclear page is rendered at 150 dpi and put to the vision
model. The type, the method and the confidence are stored. Without the vision
model a scan gets a low confidence guess from pixel heuristics.

**Native parser.** pdfplumber finds ruled tables first. Tables framed by
horizontal rules only are read with a text strategy: rows from text lines,
columns from white gaps that are free on every line. A table continues on the
next page when it is the first table there, the column count matches and the
header row repeats or the column positions match. Each row keeps its page
number and each cell keeps its bounding box in PDF points. A merged first header
row is combined with the second. A row of column numbers under the header is skipped.
Only a line that starts like a caption ("Table 6.9a: ...") is taken as a
caption, so a running page header does not split a table. A cell merged over
several rows is carried into each of them, also across a page break. Thin
spacer columns that some PDF writers draw around cells are removed by
rebuilding the columns from the cell boxes. The parser also looks for tables
on a normal sized page that the router took for a drawing.

**Title blocks.** Only the title block of a drawing is read, never the drawing
body. With a text layer the labels of `vocabulary.yaml` (DRG. NO., TITLE, REV)
are located in the bottom right region and the value next to or below each
label is taken. A scanned drawing is cropped (vision model text boxes when
present, else the bottom right region) and read by the OCR model in schema
mode. The result is validated with Pydantic, retried once and otherwise the
page is stored as unread. The chainage and the structure type are taken from
the title text only when it states them explicitly.

**Schema extraction.** The table class comes from caption keywords, then the
columns of the table, then the mapper model. A class is accepted only when the
table carries the columns that the class needs and their cells can be read;
every other table is kept as class *other* and takes part in no check. A table
or a column about the existing asset is not used. Each header is looked up in
the alias table (modifier words such as "Proposed" and "Design" are ignored).
A header that is not found goes to the mapper model as a single choice
question whose options are the schema fields plus *none*; a confident answer is
added to `cache/alias_cache.yaml`. Each cell is parsed by a plain function
(`extract/parsers.py`) that returns a value, a unit and a success flag. A cell
that fails to parse is stored as raw text with a parse flag. An empty cell
stores nothing.

**Entity matcher.** Two structure records are candidates when they come from
different tables and their chainages differ by less than the blocking
tolerance. Same type inside the match tolerance is a match with probability 1.
Every other candidate pair is a yes or no question to the matcher model. Pairs
are merged greedily, best first, and a cluster never takes two records from one
table. Road sections are matched by overlap of their ranges. BOQ items are
matched by item number, then by description.

Inside one document the matcher works on *counterpart* tables only: two tables
that print the same list, recognised by an equal title or by coinciding
chainages (typically the executive summary and a later chapter). Rows of
counterpart tables at the same chainage are the same row. Rows of unrelated
tables of one document are never matched.

**Mismatch judge.** A consistency rule emits a raw mismatch only when both
values parsed, so plain notation differences (20 m against 20.0 m, MNB against
Minor Bridge, Km 12.450 against 12+450) never reach the judge. A normaliser
drops a pure rounding difference. The judge model then chooses one of four
classes. A real conflict becomes a finding. A likely extraction error becomes
an Advisory finding under K05. A format variant or a rounding difference is
logged in `dropped_mismatch` and dropped. **A mismatch is dropped or downgraded
only when the judge is confident and did not abstain; otherwise the finding is
kept and sent to review**, so no conflict disappears on a guess.

**Confidence gate.** A finding is routed to *auto* only when every model
decision behind it has a calibrated confidence at or above the auto threshold,
no model step abstained, and every fact behind it parsed and came from a page
with status read. Model decisions behind a finding are: the table class and
the column mapping of its facts (when a model decided them), the OCR reader,
the entity match (merges for a conflict, rejected candidates for a missing
structure) and the judge. Findings from rules that use no model are routed to auto.

## The graphical interface

The reviewing officer works in one local web application (Streamlit,
`ui/app.py`), started from a desktop icon. A package is uploaded as a *check*:
the files, the role of each file, one button. The check is stored under
`projects/` with its own SQLite file, so every check keeps its findings and the
officer's decisions. The views are: New check (upload, earlier checks),
Overview (counts by severity, main observations, what was read), Findings
(filters, search, review queue), Evidence (the finding next to its two source
pages with the cells highlighted; accept or reject with a note and a reason),
Documents (pages by kind, pages not read, every table used with the columns
understood, relevant-looking tables that were not used, a page viewer) and
Export (spreadsheet, PDF report, sign-off sheet for the engineer). A rejection
with its reason is a label: `dprcheck labels` turns the decisions into label
files and `dprcheck calibrate` fits the model confidences on them.

## Data model

SQLite, one file (`store/schema.sql`). The tables of the build specification are
kept; added columns are marked in the schema file.

| Table | Content |
|---|---|
| `document` | path, title, role (schedule, report, drawing, boq, other), sha256 |
| `page` | page type, text layer flag, routing method and confidence, status read or unread with the reason |
| `raw_table` | cells with bounding boxes, caption, table class, column mapping, reader |
| `record` | one row of a table or one title block, with its kind |
| `fact` | one attribute value: normalised value, unit, raw text, parse flag, document, page, source reference, bounding box, reader, confidence |
| `entity` | records that describe the same real object, with the match probability, method and the decisions behind it |
| `finding` | rule, severity, entity, facts, requirement, message, action, model probabilities, route, officer decision and note, evidence snapshot |
| `dropped_mismatch` | mismatches that the judge dropped, with the class and the method |
| `model_call` | model, input hash, question, output, seconds |
| `run`, `stage_log` | settings, model names and versions, timing per stage |

A finding stores a snapshot of its evidence, so it stays readable after a
stage is rerun. Officer decisions are carried to the next run by a signature
of the rule and the evidence.

## Models

Four open models sit behind adapters (`models/`). The rest of the code never
imports a model package. `settings.yaml` (`model_roles`) says which adapter
serves which role, so a model can be swapped without a code change.

| Role | Question or task | Default adapter |
|---|---|---|
| vision | page type on unclear pages, text boxes on drawings | Mirage |
| ocr | scanned tables, title blocks of scanned drawings | GLM-OCR, then PP-StructureV3 |
| mapper | table class, column field | Laya |
| judge | mismatch class | Kev (the specification names Laya; see accuracy.md) |
| matcher | same structure, yes or no | Kev |

The five decision questions live in `config/questions.yaml`.

## Configuration

| File | Content |
|---|---|
| `settings.yaml` | paths, router thresholds, model roles and settings, gate thresholds, temperatures |
| `vocabulary.yaml` | structure types, header aliases, table class keywords, title block labels |
| `rules.yaml` | tolerances, required fields, severities, rule names |
| `code_limits.yaml` | IRC and MoRTH limits, written by a highway engineer. Empty: the L rules are disabled |
| `questions.yaml` | wording of the decision questions |
| `templates.yaml` | text of every finding |

No domain value is in the code. A missing value stays empty and is reported.

## Scale

The store is one SQLite file and the stages are independent, so a larger DPR
is handled by running the readers per document and in parallel. Model calls
are cached by input hash, so a resubmitted DPR pays only for the pages that
changed. The measured speed per stage is in accuracy.md.

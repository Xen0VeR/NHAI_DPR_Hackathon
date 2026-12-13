# DPR Validation Assistant (`dprcheck`)

Technical schedule validation and cross-document consistency checking for
Detailed Project Reports of National Highway projects. Built for the NHAI
Innovation Hackathon 8.0.

The tool reads the PDF and spreadsheet files of one DPR, stores every value
with its document, page and table or drawing reference, matches the same
structure across documents, runs rules in plain code and shows the findings to
the reviewing officer with both source pages side by side. Every finding is
marked **Machine generated. Pending officer review.**

Everything runs on the local machine. No page leaves it.

## Status

| | |
|---|---|
| Pipeline, all nine stages | built and tested, complete on fallbacks alone |
| Rules | C01 to C05, K01 to K06, A01 to A04 built, plus three added during the build: C06 (BOQ amount between two tables), A05 (section length against its chainages), A06 (amount in rupees against crores). L rules (code limits) built but disabled: the limits file is empty until a highway engineer fills it |
| Models | Kev, Laya, GLM-OCR, Mirage and PP-StructureV3 run locally behind adapters |
| Graphical interface | upload a DPR, run the check, review findings with evidence, browse documents and tables, export. No command line needed |
| XLSX and PDF export | built |
| Evaluation harness | built: extraction, router, decisions and calibration, seeded errors, speed |
| Real reports | run on five real reports in `Dpr_reports/` (four projects). It found, among others, a subway printed as 90 m in the executive summary and 100 m in chapter 8, a major bridge printed as 5 x 33 and 4 x 33, and a cost abstract that differs between two chapters. See `docs/accuracy.md`, Part A |
| **Hackathon sample package (NH-753B)** | run on 14 December: 734 pages in 95 s. Schedule B and the main report agree on all 33 matched underpasses and flyovers, the two TCS schedules agree in all 126 sections, and 150 BOQ items multiply correctly. Found: a major bridge at Km 147+960 in one table of Schedule B and 147+970 in another, 11 pedestrian underpasses stated against 12 listed, two sub-estimates that differ between the cost workbook and the report, and total labels that name the wrong rows. See `docs/accuracy.md`, Part A0 |

Read `docs/limitations.md` before a demonstration.

## The graphical interface

The reviewing officer does not need the command line.

1. Double-click **DPR Validation Assistant** on the Desktop (or run `./start_gui.sh`). A browser window opens
   at http://127.0.0.1:8501. Closing the terminal window that appears stops the program.
2. **New check**: drop the DPR files (PDF reports, schedules and drawings; Excel BOQ and cost estimates),
   say what each file is or leave it on automatic, and press **Run the check**. A 240 page report takes about
   20 seconds with rules only and under a minute with the AI models.
3. **Overview**: the counts by severity, the main observations, and what was read.
4. **Findings**: every finding, with filters, a search box and the review queue. Click a row to open it.
5. **Evidence**: the finding next to its two source pages with the cells highlighted, and Accept / Reject
   with a note. A rejection asks for the reason, which later tunes the model confidences.
6. **Documents**: pages by kind, pages that were not read, every table that was used with the columns the
   tool understood, relevant-looking tables that were not used, and a page viewer.
7. **Export**: the spreadsheet and the PDF review report, the sign-off sheet for the engineer, and running a
   check again.

Each upload is kept as a check under `projects/` (not tracked) with its files, results and decisions, and
appears in the list on the first screen. The hackathon package (NH-753B) and the five other reports are
already there as checks. "Also use the AI models" is off by default: rules only is the mode that was
measured on real reports.
Pictures of the screens are in `docs/img/`.

## Quick start (command line)

```bash
cd dprcheck
source ../Hvenv/bin/activate          # Python 3.12 environment with the package installed
pip install -e ".[dev]"               # only on a new machine
pytest                                # 163 tests, no model and no DPR file needed
```

### Demonstration on the synthetic package

```bash
dprcheck synth data/synthetic                       # fictitious DPR with planted errors, plus label files
dprcheck --db out/synthetic.db run data/synthetic   # ingest, read, extract, match, check, export
dprcheck --db out/synthetic.db ui                   # review screen on http://127.0.0.1:8501
```

Add `--no-models` after `dprcheck` to run on the fallbacks only (about one
second, no GPU). Sample outputs of the synthetic run are in
`docs/sample_outputs/`; pictures of the review screen are in `docs/img/`.

### The real reports

Each report in `Dpr_reports/` is one project. A project is one folder under
`data/` (links to the files are enough), with its own database:

```bash
dprcheck --db out/real/dpr-1.db run data/dpr-1 --out out/real/dpr-1.xlsx
dprcheck --db out/real/dpr-1.db export out/real/dpr-1.xlsx --pdf
dprcheck --db out/real/dpr-1.db ui
```

`data/dpr-1`, `data/dpr-2`, `data/nh515-s3` (main report and drawings of the
same project) and `data/dpr-5` are set up this way, and `out/real/` holds
their spreadsheets and PDF reports, with fallbacks only and with all models
(`*_models`). A single report is checked for internal consistency: the tables
it prints twice, its summary of structures and its cost abstract.

### Running on a new DPR package

1. Copy or link the PDF and spreadsheet files of one project into a folder
   under `data/`. This folder is ignored by version control. Never commit it.
2. If the file names do not show the role of each document, write
   `data/<name>/manifest.yaml`:

   ```yaml
   roles:
     Schedule_B.pdf: schedule      # schedule | report | drawing | boq | other
     Volume_1_Main_Report.pdf: report
     Volume_9_Drawings.pdf: drawing
     BOQ.xlsx: boq
   ```
3. `dprcheck --db out/<name>.db run data/<name>` then `dprcheck --db out/<name>.db ui`.
4. Look at the Summary view first: pages unread, tables that were not
   classified and cells that did not parse show what the vocabulary is missing.
   Add header wordings and structure types to `config/vocabulary.yaml` and run
   again. Rerunning is cheap: model outputs are cached.
5. Confirm the numbers in `config/rules.yaml` (all placeholders) and set
   `project_length_m`.
6. Type the label files (`labels/README.md`), run the evaluation commands and
   `dprcheck calibrate`, and put the printed numbers into `docs/accuracy.md`.

## Commands

```
dprcheck ingest  data/            register documents, route pages; prints page counts by type
dprcheck read                     native parser, sheet reader, title blocks, OCR
dprcheck extract                  table class, column mapping, records and facts
dprcheck match                    entities
dprcheck check                    rules, judge and gate; prints the findings
dprcheck export  out/findings.xlsx [--pdf]
dprcheck run     data/            all of the above
dprcheck eval    extraction | router | decisions | seeded | speed | planted
dprcheck eval    coverage         relevant-looking tables that were not used, and why
dprcheck eval    blind labels/blind --project NAME   against labels typed blind from page images
dprcheck labels                   turn the officer's Accept / Reject decisions into label files
dprcheck calibrate [--labels DIR] [--reset]
dprcheck config-review out/config_review.xlsx      sign-off sheet for the engineer
dprcheck ui [--open]              the graphical interface (upload, run, review, export)
dprcheck synth   data/synthetic   synthetic package for tests and demonstrations
```

Global options, before the command: `--db FILE` (default `dprcheck.db`),
`--no-models` (fallbacks only), `--online` (allow weight downloads; the
default sets `HF_HUB_OFFLINE=1`). Every stage reads from and writes to the
store, so any stage can be rerun alone.

## From officer decisions to calibrated confidences

The review screen is also the labelling tool. Every Accept is a label "real
conflict". A Reject asks why (same value in another notation, rounding, misread
by the tool, not the same structure). Then:

```bash
dprcheck --db out/real/dpr-2.db labels       # decisions -> labels/mismatches.csv, labels/pairs_states.jsonl
dprcheck calibrate                           # fit one temperature per question, store it in settings.yaml
```

The specification asks for about 50 mismatch labels and about 100 pair labels
before the fit. Until then the settings stay uncalibrated and say so.

## Configuration

All domain values are in `config/`. Nothing of the kind is in the code.

| File | Content | State |
|---|---|---|
| `settings.yaml` | paths, router thresholds, model roles, gate thresholds, temperatures | uncalibrated (temperature 1) |
| `vocabulary.yaml` | structure types, header aliases, keywords | starting list, to be checked against the sample |
| `rules.yaml` | tolerances, required fields, severities | **placeholders, to be confirmed by the team** |
| `code_limits.yaml` | IRC and MoRTH limits | **empty on purpose: a highway engineer writes it** |
| `questions.yaml` | the five decision questions | as in the specification, plus a drawing list option |
| `templates.yaml` | text of every finding | one template per rule |

## Models

Each model is optional and sits behind an adapter with a fallback. The
package imports and runs with none of them installed. `settings.yaml`
(`model_roles`) says which adapter serves which role.

| Role | Adapter | Model | Runs on | Licence |
|---|---|---|---|---|
| matcher, judge | `kev` | `jaredpalmer/kev-4b@v1.0` on `Qwen/Qwen3.5-4B-Base`; code `github.com/jaredpalmer/kev` 0.1.0 | GPU, local server on 127.0.0.1 | Apache-2.0 |
| mapper | `laya` | `convaiinnovations/laya`, checkpoint `typed-decisions`; PyPI `laya` 0.6.0 | GPU or CPU, in process | Apache-2.0 |
| ocr | `glmocr` | `zai-org/GLM-OCR` through `transformers` | GPU, worker process | MIT (confirmed on the model card) |
| vision | `mirage` | Cactus Compute Mirage; PyPI `cactus-compute` 4.3.1 | CPU, in process | Apache-2.0 |
| ocr, second | `ppstructure` | PaddleOCR PP-StructureV3; `paddleocr` 3.8.0, `paddlepaddle` 3.3.1 | CPU, worker process | Apache-2.0 |

Three adapters need their own Python environment because their packages pin
versions that conflict with the main one. They are not part of the repository
(`.venvs/`, `third_party/`). As set up on the build machine:

```bash
# Kev: its own environment (it pins torch below 2.9), code from the repository
git clone https://github.com/jaredpalmer/kev third_party/kev      # commit 799b730 was used
python3 -m venv .venvs/kev && .venvs/kev/bin/pip install ./third_party/kev
#   -> torch 2.8.0 (CUDA 12.8 build), transformers 5.17.0, peft 0.21.0

# GLM-OCR: torch, torchvision and transformers. Do NOT install the `glmocr` SDK:
# its default configuration sends pages to a hosted API.
python3 -m venv .venvs/glmocr && .venvs/glmocr/bin/pip install torch torchvision "transformers>=5.3" accelerate pillow
#   -> torch 2.15.0, torchvision 0.29.2, transformers 5.27.1

# PP-StructureV3 (CPU)
python3 -m venv .venvs/paddle && .venvs/paddle/bin/pip install paddlepaddle paddleocr
#   -> paddlepaddle 3.3.1, paddleocr 3.8.0

# In the main environment
pip install laya cactus-compute         # laya 0.6.0 brings torch and transformers
```

These lines record what is installed; they were not replayed on a clean
machine. The first run of each model downloads its weights (about 25 GB in the
Hugging Face cache for all of them, 1.1 GB for PaddleOCR). Use
`dprcheck --online …` or the scripts in `tools/smoke_*.py` for that first
run. Afterwards the pipeline runs with no network access.

`DPRCHECK_DISABLE_MODELS=mirage,glmocr` switches single adapters off for one
command.

## Repository layout

```
config/            settings, vocabulary, rules, code limits, questions, templates
src/dprcheck/
  cli.py pipeline.py config.py
  store/           db.py, schema.sql
  ingest/          pdf.py, router.py
  readers/         native.py, ocr.py, sheets.py, titleblock.py
  extract/         tables.py, columns.py, parsers.py, records.py
  models/          base.py, cache.py, fallbacks.py, kev.py, laya.py, glmocr.py,
                   mirage.py, ppstructure.py, cascade.py
  match/           blocking.py, matcher.py
  rules/           base.py, consistency.py, completeness.py, arithmetic.py, limits.py
  judge/           mismatch.py
  gate/            calibrate.py, gate.py
  report/          templates.py, excel.py, pdf.py
  ui/              app.py (graphical interface), projects.py (uploaded checks)
  eval/            extraction.py, decisions.py, seeded.py, speed.py, synth.py
tests/             parsers, rules, matcher, gate
tools/             smoke tests of the model adapters, screenshot helper
docs/              architecture, validation logic, accuracy, limitations, concept note,
                   sample outputs, pictures
data/ cache/ out/ labels/     ignored by version control
```

## Hackathon deliverables

| Deliverable | Where |
|---|---|
| Concept note | `docs/concept_note.md` (draft for the team to edit) |
| Prototype demonstration | the graphical interface (desktop icon or `./start_gui.sh`) on a real report, plus a screen recording by the team |
| Sample outputs | `out/real/*.xlsx` and `out/real/*.pdf` for the five real reports (not tracked: they hold report text). `docs/sample_outputs/` holds the synthetic run |
| Technical documentation | `docs/architecture.md`, `docs/validation_logic.md`, `docs/accuracy.md`, `docs/limitations.md` |
| Source code | this repository without `data/`, `cache/`, `out/` and `labels/` |

## Confidentiality

The sample DPR is for hackathon use only. It stays in `data/`. No file, page
image or extracted text from it is committed, uploaded or sent to a hosted
service. `data/`, `cache/` (page renders and model outputs), `out/`, `*.db` and
the label files are ignored by version control. Check `git status` before a
commit: an export or a database of a real run must never be added.

## Licences

This code: Apache-2.0 (see `pyproject.toml`).

| Component | Licence |
|---|---|
| Kev code and weights (`jaredpalmer/kev`) | Apache-2.0 |
| Laya package and checkpoints | Apache-2.0 |
| GLM-OCR weights (`zai-org/GLM-OCR`) | MIT |
| Mirage package, engine and weights (Cactus Compute) | Apache-2.0 |
| PaddleOCR, PaddlePaddle, PP-StructureV3 models | Apache-2.0 |
| PyMuPDF 2.2 | AGPL-3.0 or Artifex commercial licence |
| pdfplumber, pydantic, PyYAML, RapidFuzz, typer, openpyxl, pytest | MIT |
| pandas, numpy, scipy | BSD-3-Clause |
| Streamlit, transformers | Apache-2.0 |
| torch | Apache-2.0 and BSD-style component licences |
| Pillow | MIT-CMU |

The model licences were read from the model cards and repositories in December
2026. The library licences were read from the metadata of the installed
packages. The base models that Kev and Laya build on (Qwen3.5) carry their own
licence, which was not checked: read it on the model card before any use
beyond the hackathon. PyMuPDF is AGPL: a deployment beyond the hackathon needs
either compliance with the AGPL or a commercial licence. The licence of this
code is set to Apache-2.0 in `pyproject.toml`; the team should confirm it.

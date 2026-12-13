# DPR Validation Assistant

**Concept Note. NHAI Innovation Hackathon 8.0. Problem area: automated validation of Detailed Project Reports.**

## 1. The problem

The sample package supplied for this hackathon (NH-753B, Netrang to Sagbara) holds 13 files and 734 pages: four technical schedules, a cross-section schedule, a main report, a pavement design report, a traffic report, three drawing volumes, an alignment workbook and a cost estimate workbook of 74 sheets. Every Detailed Project Report (DPR) that reaches the National Highways Authority of India (NHAI) is of this kind, and many are several times larger. The same bridge, underpass or road section is described in the schedules, in the report, in the drawings and in the Bill of Quantities (BOQ), by different authors and in different revisions.

Review of such a package is manual, sample based and dependent on the workload of the reviewing officer. An officer cannot compare every row of Schedule B with the corresponding row of the report. Contradictions between documents therefore tend to surface during execution rather than during review, when they are far more costly to resolve.

## 2. The proposed solution

The DPR Validation Assistant automates two parts of the review: technical schedule validation and cross-document consistency checking. It reads the PDF and spreadsheet files of one DPR package, extracts the structures, road sections and cost items together with their source references, matches the same object across documents, and reports where the documents disagree or are incomplete.

The tool is built for reliability and explainability rather than for conversation. It is not a chatbot. Each observation states the two values that conflict, the document, page and table from which each was read, the requirement relied upon, and a suggested compliance action. Observations are classified as Critical, Major, Minor or Advisory. A value that a document does not state is reported as not stated, and a page that could not be read is reported as unread. Nothing is filled in by inference.

The tool assists the reviewing officer rather than replacing the review. Every finding carries the label "Machine generated. Pending officer review." and remains pending until the officer accepts or rejects it with a note.

## 3. Method

The pipeline has nine stages. A page router sorts pages by type. A native parser, an optical character recognition (OCR) model and a sheet reader read them. Schema extraction turns table rows into typed records, with one stored fact per value and its source. An entity matcher groups the records that describe the same structure. A rule engine compares them. A mismatch judge filters harmless differences of notation, a confidence gate decides what must be reviewed by hand, and a review screen presents each finding beside its two source pages with the relevant cells highlighted.

Three design choices make the result trustworthy.

1. **Models perceive and judge; code checks.** Models are used only to read a page or to answer one narrow, typed question (whether two rows describe the same structure; which of four reasons explains a difference). Every finding comes from a rule written in plain code, and its text comes from a template. No generative model writes for the officer, so the tool cannot invent an observation.
2. **Confidence decides the route.** A finding is released automatically only when every model step behind it is confident. Everything else goes to a review queue. An uncertain model answer can never make a conflict disappear.
3. **Processing is fully local.** All models are small open models that run on one workstation. No page of a DPR leaves the machine.

The rule catalogue covers consistency (structure type, span arrangement, length and width, chainage, lane configuration and cross-section type, cost amounts), completeness (structures missing from a schedule or from the report, summary counts, empty required fields, unread pages, gaps and overlaps in road sections) and arithmetic (quantity times rate, subtotals and totals, duplicated items, section lengths). Limits from Indian Roads Congress (IRC) codes and Ministry of Road Transport and Highways (MoRTH) requirements are held as data that a highway engineer writes and signs off; the tool applies them and cites the clause. No such limit is built into the code.

## 4. Results on the hackathon sample package

The NH-753B package is processed in about 95 seconds on one workstation, without any model. Of 589 tables found, 50 are schedules, summaries or cost tables and enter the checks.

Most of the package is consistent, and the tool says so. All 33 underpasses and flyovers that appear both in Schedule B and in the main report carry the same chainage and the same span arrangement. All 126 stretches of the cross-section schedule agree between Schedule B and the separate schedule. Quantity times rate equals the amount for all 150 BOQ items that carry the three values.

The tool reports 38 findings (4 released automatically, 34 for review). The principal ones are listed below; the first two were verified against the pages.

| Observation | Where |
|---|---|
| A major bridge stands at Km 147+960 in one table and at Km 147+970 in another | Schedule B, pages 33 and 41 |
| The summary of structures states 11 pedestrian underpasses; the list beneath it has 12 rows, as does Schedule B | Main report, Tables 6-8 and 6-12 |
| Two sub-estimates (grade separated structures, bus bays) carry different amounts in the cost workbook and in the report | Workbook sheet RECAP (HAM); main report, Table 10-1 |
| Two totals of the project cost are labelled with rows that do not add up to them (the amounts agree; the labels name the wrong rows) | Main report, Table 10-1, and the workbook |
| Five sheets of the cost workbook hold formulas without stored values, one of them with broken references | Cost estimate workbook |

![The review screen: a finding with its two source pages.](img/submission_evidence.png)

On five further real reports (four projects, 846 pages) the same tool found, among others, a subway printed as 90 m long in an executive summary and 100 m in the corresponding chapter, and a major bridge printed as 5 x 33 m and as 4 x 33 m. Extraction was scored there against labels typed blind from page images: 711 of 732 values were identical, and the 21 that differ are one labelling convention rather than misreadings.

## 5. Technology stack

The tool is written in Python. PyMuPDF and pdfplumber read PDF text and tables; pandas and openpyxl read spreadsheets; Pydantic types the records; SQLite stores every fact with its source; RapidFuzz provides the matching fallback; Streamlit provides the graphical interface. Four open models sit behind adapters, each with a fallback in code: Mirage (page type and text boxes), GLM-OCR (scanned tables and title blocks), Laya and Kev (typed decisions). The pipeline is complete without any of them, so it runs on a machine without a graphics card. The reviewing officer uses a graphical interface only: files are uploaded, the check is run with one button, and the findings are reviewed and exported on screen.

## 6. Intended application, limits and further development

A reviewing officer loads a DPR package and receives, in minutes, a ranked list of discrepancies with page references, rather than sampling pages by hand. The officer works through the review queue, records a decision on each finding, and exports the result as a spreadsheet or a PDF report for the consultant. The same record supports a second run on the resubmitted DPR.

The limits are stated plainly. The sample package was first processed a few hours before submission, and the reader was extended for it during that time. Tolerances and severities are placeholders until a highway engineer confirms them. No code limit is loaded. Drawings are read only for their title blocks, and structures described only in running text are not extracted. The models are not yet calibrated on labelled DPR data; on the sample package they added no finding that the rules had missed, and the measured, recommended mode is therefore rules only.

Further development follows from these limits: confirmed tolerances and code limits from NHAI engineers, calibration from the decisions that officers record in the review screen, and comparison of two submissions of the same DPR so that the officer sees which observations were closed.

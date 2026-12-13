# Label files

Plain CSV so that a team member can fill them in a spreadsheet. Files in this
folder are ignored by version control because they hold text typed from the
DPR. Only this note is tracked.

| File | Columns | How many | Used by |
|---|---|---|---|
| `rows.csv` | `doc,page,table_ref,row_no,attribute,value` | 30 to 50 schedule rows typed by hand from the PDF | `dprcheck eval extraction` |
| `pages.csv` | `doc,page,page_type` | 30 pages | `dprcheck eval router` |
| `titleblocks.csv` | `doc,page,drawing_no` | 10 drawings | `dprcheck eval extraction` |
| `pairs.csv` | `record_id_a,record_id_b,same_structure` | about 100 pairs | `dprcheck eval decisions`, `dprcheck calibrate` |
| `mismatches.csv` | `attribute,raw_a,raw_b,label` | about 50 items | `dprcheck eval decisions`, `dprcheck calibrate` |
| `columns.csv` | `kind,header,sample_1,sample_2,sample_3,field` | 20 or more headers | `dprcheck eval decisions`, `dprcheck calibrate` |

Notes for the person who types the labels:

- `doc` is the file name. `page` is the page number shown in a PDF viewer.
  `table_ref` is the table number as printed (`Table B-1`) or the sheet name.
  `row_no` counts data rows from 1 below the header (for a sheet: the Excel row number).
- `attribute` is a schema field: `chainage_m`, `structure_type`,
  `span_arrangement`, `total_length_m`, `deck_width_m`, `from_chainage_m`,
  `to_chainage_m`, `lane_configuration`, `carriageway_width_m`, `item_no`,
  `description`, `unit`, `quantity`, `rate`, `amount`.
- `value` is the cell text exactly as printed.
- `page_type` is one of `text`, `table`, `drawing`, `map`, `photo`, `blank`.
- `same_structure` is `yes` or `no`. Record ids are shown by
  `sqlite3 dprcheck.db "select record_id, doc_id, kind, row_no from record"`.
  Label the candidate pairs that are hard: neighbours within 100 m, and rows
  whose type or span differs between documents.
- `label` in `mismatches.csv` is one of `real_conflict`, `format_variant`,
  `rounding`, `extraction_error`.
- `field` in `columns.csv` is a schema field of that `kind`
  (`structure`, `section`, `boq_item`, `summary_count`, `drawing`) or `none`.

`labels/synthetic/` is written by `dprcheck synth`. Its files are built by rule
from fictitious values. They let every evaluation command run before the hand
labels exist. Numbers measured on them do not describe the real sample DPR.

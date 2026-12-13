# Changelog

## 0.10.19
- Page-level result jump: results carry page and passage, and Enter opens the preview at the matching PDF page.
- Query-free filtering: search by type, date and folder without a ready model, with combined filters, paging and saved-search restore (legacy databases migrate in place).
- OCR review: retry a single failed scanned page without disturbing other pages, text or job records.
- Document identifiers: exact number lookup over PDF text and OCR output, handling leading zeros, revisions and numbers split across chunk boundaries; stored documents are backfilled.
- Scan summary: new/updated/missing/unreachable breakdown retained beyond scan-manifest cleanup.
- Reliability fixes from the pre-release audit; dependency bumps (pypdfium2 5.15.2, PySide6-Essentials 6.12.1).

## 0.10.18
- Visual design refresh ("Archival Studio" language): expanded light/dark token palettes, sharper single-surface hierarchy, segmented view switch, icon refresh and theme-aware navigation rail with active accent. No logic or translation-key changes.
- Empty-row heights updated to match the new metrics (compact 58).

## 0.10.17
- English presentation refresh: rewritten README, English screenshots, issue/PR templates and missing UI translation entries so English builds show translated labels for search history, filters and source counts.
- Source panel no longer touches deleted Qt objects during resize (shiboken validity guard), closing a rare crash path.

## 0.10.16
- Automatic embedding batch tuning: starts at the normal setting and grows it gradually while the queue stays deep and resources allow; failed trials never consume the normal quota, throughput is measured from actually written chunks per second.
- GPU memory probe no longer blocks: queried from the same executable in the background with a 120-second cache; falls back to the normal setting when uncertain.
- Shared progress bar with percentage text across model download, updates, OCR, setup and scan; indeterminate animation where no total exists.

## 0.10.15
- Semantic search quality and result paging fixes.

## 0.10.13
- Model download and partial-scan fixes.

## 0.10.12
- In-app update reliability release.

## 0.10.11
- Password migration, theme button, type filter, CLI output.

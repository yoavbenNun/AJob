# Apply: exact source PDF evidence ordering (disconnected)

The regular master is PDF, not DOCX. This renderer changes exact source PDF
text-show operands, rather than rebuilding the design or covering old text.
It supports one unencrypted A4 PDF, simple WinAnsi Helvetica, an owner-reviewed
contiguous group of two to eight independent complete single-line facts, and
ordinary existing links. Arbitrary rewriting, wrapped paragraphs and complex
layouts remain unsupported. No generic PDF fallback.

## One-time local mapping

Use the explicitly configured current owner-local master. Never infer a backup
or older tailored file. Configure trusted absolute paths to local pdftoppm and
either pdftotext (bbox-layout) or bundled PDF skill Python with pdfplumber,
using PopplerPdfValidator(pdftotext, pdftoppm, geometry_python).
Fixed subprocess commands use stdin/stdout only, no private paths or files.
discover_pdf_evidence_groups(source, validator=validator) returns layout-compatible
groups with actual source text; show these only in the authenticated local
setup UI. Geometry does not prove semantic equivalence. The owner must confirm
independent complete facts in one context, not headings, dates, contact info,
linked lines or wrapped fragments, and assign confirmed fixed vocabulary tags.

approve_pdf_mapping(source, slots=tuple(PdfLineSlot(operation_index, topics),
...), validator=validator, approved=True) returns only a digest, indexes and
tags for owner-private local storage. The caller must implement genuine user
authorization; the boolean does not substitute for authenticated UI. A master
change invalidates mapping.

## Per-job generation

prepare_mapped_pdf_ordering(source, mapping, target_topics=confirmed_topics,
validator=validator) verifies the source and baseline render before billing.
Pass prepared.ordering to suggest_ordering. The provider receives opaque
fact IDs and fixed vocabulary tags only, never text or source document.
Tags may still be pseudonymous personal data, not anonymous.

build_candidate_pdf(source, prepared, validated_plan, validator=validator,
approved=True) returns in-memory bytes only when structural, links, page,
independent selectable text line positions/widths, and full 120 dpi raster
comparisons outside selected regions pass. The source is never modified.
No publication, status transition, network, or live web route.

Tests use only fictional vector PDF fixtures. Actual local geometry plus
Poppler raster test requires installed renderers. For Windows where pdftotext
is absent, set process-only AJOB_TEST_PDF_GEOMETRY_PYTHON to the verified
bundled PDF-skill interpreter. Structural and layout rejection tests always
run. No new PDF/image dependency or installed converter. The optional
integration test skips only if neither text renderer exists.

A local read-only compatibility probe accepted the regular master and found
layout-compatible groups, without making or persisting a real candidate or
approved semantic mapping. Actual output still needs owner-local semantic
review and visual inspection before use.


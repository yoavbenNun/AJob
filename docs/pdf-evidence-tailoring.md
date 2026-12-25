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


## Owner-approved variant wording groups

The PDF-only renderer can also choose between up to eight total exact,
pre-reviewed variants spanning up to four disjoint source groups of one to
eight lines each. Each group starts with the exact original text. Alternatives
must preserve complete facts, line count, font repertoire (ASCII alternatives),
and original maximum width; they may change local wording or emphasize a
confirmed skill. No model-authored free text is accepted. The owner-reviewed
mapping contains private text and must stay in protected local storage.

Use approve_pdf_variant_mapping(source,groups=tuple(PdfVariantGroup(slots,
variants)),validator=validator,approved=True). Each PdfApprovedVariant
has immutable lines and confirmed Topic tags. The exact original variant
is first. Every alternative is independently built and raster/geometry tested
locally during the one-time review. prepare_mapped_pdf_variants then builds
a single bounded opaque ordering request whose fact IDs correspond to
variants; build_candidate_variant_pdf chooses the highest-ranked approved
variant in each group, validates the combined output against the original
source and performs no save or submission. Each group may keep the original.
The owner's semantic approval, source hash and local privacy rules still
apply. This is a selection architecture, not an arbitrary generative editor.

Renderer isolation: each trusted absolute executable launches in its own
resolved directory, with an empty environment on POSIX or only OS-derived
SystemRoot on Windows. No inherited service/database/API credentials, PATH,
Python configuration, temporary directory or Poppler override variables.

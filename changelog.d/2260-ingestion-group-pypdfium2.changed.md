- **Ingestion dependency group (#2260)** — markitdown 0.1.10, pdfplumber 0.11.11 and pymupdf /
  pymupdf4llm / pymupdf-layout 2.2 (Dependabot), with `pypdfium2` raised from 5.13.0 to 5.15.2
  because pdfplumber 0.11.11 requires `pypdfium2>=5.15.2`; the old pin made every install fail
  with ResolutionImpossible. The ingestion version guard in
  `tests/integration/test_ingestion_tooling.py` moves with the lock.

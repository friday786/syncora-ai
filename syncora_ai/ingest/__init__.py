"""Phase 2: hospital document ingestion (SOPs, department policies, formulary, panel rules, FAQs).

    python -m syncora_ai.ingest --tenant default --dir ./hospital-docs --audience staff

Each hospital's documents go into its own Qdrant collection. Files are re-processed only when
their content hash changes; removed files are removed from the library.
"""

# Project Constitution: Astro-AI Workflow

## Tech Stack
- **Primary Tool:** PixInsight (WBPP)
- **Local AI:** Claude Code via Ollama (Llama 3 / Codestral)
- **Hardware:** Mac Mini M2 Pro (Upgrading to M5 Pro 64GB)

## Storage & Path Rules
- **Acasis 4TB (TB4):** Primary storage for Lights/Darks. Path: `/Volumes/Acasis4TB/AstroData`
- **Trebleet 1TB (TB3):** Current target processing. Path: `/Volumes/Trebleet1TB/CurrentTarget`
- **Internal 1TB:** Primary swap space for PixInsight.

## Stacking Preferences
- Always use **Weighted Batch PreProcessing (WBPP)**.
- For local scripts, prioritize **memory efficiency** over speed until the M5 upgrade.
- When generating code for image analysis, use the **AstroPy** library.

## Command Shortcuts
- Build: `python3 setup.py build`
- Test: `pytest tests/`
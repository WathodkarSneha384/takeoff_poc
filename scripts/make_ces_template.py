"""Build the export template from any completed CES quantities workbook.

    python scripts/make_ces_template.py "Q251209 Quantities-PT.xlsx" [out.xlsx]

(The app does the same via Settings > Workbook template / POST /api/template.)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.export.template_builder import build_template  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "app" / "export" / "templates" / "Quantities-PT.xlsx"

if __name__ == "__main__":
    print(build_template(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else OUT))

"""Drawing intelligence handover (Solvrr Universal Drawing Inspector, sections 18-20).

A customer-independent description of what the drawings show and what was measured: document register,
drawing dictionary, structural elements with geometry, quantities, method, evidence and status, and an
exception register. Customer estimating (app.profiles, app.review.rules) consumes this; it never changes it.
"""
from app.inspector.handover import project_handover, elements_table  # noqa: F401

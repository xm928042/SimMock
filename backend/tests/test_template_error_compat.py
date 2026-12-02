"""Compatibility exports from app.template.errors are public imports."""

from app.bilingual import en_of as canonical_en_of
from app.template.errors import en_of


def test_en_of_remains_a_compatibility_reexport():
    assert en_of is canonical_en_of

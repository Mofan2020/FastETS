"""The handwriting studio: turn a person's own strokes into typeset pages.

This sub-package implements the *oh?* handwriting feature:

* :mod:`fastets.handwrite.model`    - on-disk model (kits, papers, session)
* :mod:`fastets.handwrite.paper`    - photo analysis (page bounds, rules, grid)
* :mod:`fastets.handwrite.fontbuild`- stroke data -> TrueType font files
* :mod:`fastets.handwrite.formula`  - LaTeX-ish math rendered through mathtext
* :mod:`fastets.handwrite.doc`      - a small Markdown reader
* :mod:`fastets.handwrite.typeset`  - document + paper -> positioned glyphs
* :mod:`fastets.handwrite.render`   - PNG preview and vector PDF output
* :mod:`fastets.handwrite.api`      - the pywebview bridge mix-in
"""

from __future__ import annotations

__all__ = ["MODULE_TITLE"]
MODULE_TITLE = "手写仿写"

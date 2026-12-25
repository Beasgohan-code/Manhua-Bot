"""Manhua Bot package.

Import-time scraper upgrade: swap BeautifulSoup's pure-Python html.parser
for the C-backed lxml parser everywhere scrapers ask for "html.parser"
(221 call sites across the manga/anime scraper libraries). lxml parses
10-50x faster and holds a fraction of the transient RAM on big catalogue
pages — on a 512 MB host that is the difference between a spike and a
shrug. The patch only applies when lxml is actually importable; otherwise
the stock parser is used untouched.
"""

try:
    import lxml  # noqa: F401  (presence check)
    import bs4 as _bs4

    _StockSoup = _bs4.BeautifulSoup

    class _FastSoup(_StockSoup):
        """BeautifulSoup that serves lxml whenever html.parser was asked for."""

        def __init__(self, markup=None, features=None, *args, **kwargs):
            if features == "html.parser" or features is None:
                # None: bs4 would guess lxml anyway here (no html5lib in
                # requirements); passing it explicitly silences the warning.
                features = "lxml"
            super().__init__(markup, features, *args, **kwargs)

    _bs4.BeautifulSoup = _FastSoup
except Exception:  # lxml/bs4 missing: stock behaviour, scrapers still work
    pass

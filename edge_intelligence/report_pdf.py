"""The report as a PDF: the same five A4 pages as the HTML report, laid out by WeasyPrint.

WeasyPrint turns HTML and CSS into PDF pages itself (no browser, no script), so text and charts land
exactly where the HTML puts them, and the SVG charts stay vector. It is the `[pdf]` extra; without it
the engine still writes the HTML, JSON and Markdown reports and says so.

Nothing is fetched while rendering: the report has no external file, and any URL is refused.
"""


def available():
    try:
        import weasyprint  # noqa: F401
        return True
    except (ImportError, OSError):          # OSError: the Pango libraries are missing
        return False


def _no_fetch(url, *a, **kw):
    raise ValueError('the report loads nothing from outside: %s' % url[:80])


def render(html):
    """HTML (from report_html.render) -> PDF bytes."""
    from weasyprint import HTML
    return HTML(string=html, url_fetcher=_no_fetch).write_pdf()

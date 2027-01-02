"""The branded HTML report: complete, escaped, script-free, and served with a strict policy."""
import re
from datetime import timedelta
import threading
import urllib.request

from conftest import NOW

from edge_intelligence import cli, engine, report_html
from edge_intelligence.config import Config


def test_the_report_has_every_section_credits_and_no_script(cfg):
    cfg.report = {'organisation': 'Example Utility', 'prepared_for': 'Operations'}
    rep = engine.run(cfg, now=NOW, narrate=False)
    html = report_html.render(rep)
    for part in ('edge-intelligence', 'powered by EdgeShell', 'Fleet health', 'Ratios and response', 'Act now',
                 'Fleet trends', 'Nodes that need attention', 'Day-by-day state', 'Risk and data quality',
                 'Product life cycle', 'Hours of data to trust less', 'How this report is made', 'The pipeline',
                 'EdgeShell', 'SenseHive', 'Heartbeat agent', 'host-guard', 'edge-intelligence L1', 'edge-intelligence L2',
                 'edge-intelligence L3', 'Acronyms', 'Example Utility', 'Prepared for Operations', 'Breiman'):
        assert part in html, part
    assert html.count('class="page"') == 6                                     # six pages, one glance each
    assert '<script' not in html.lower() and 'javascript:' not in html.lower()
    assert '<svg' in html and 'Replace or upgrade the 5 V supply' in html      # a rule-based action for the weak supply
    assert not re.search(r'(src|href)="http://', html)                       # no external resource loaded


def test_the_overview_counts_every_node_once(cfg):
    rep = engine.run(cfg, now=NOW, narrate=False)
    ov = rep['overview']
    assert ov['healthy'] + ov['watch'] + ov['act_now'] + ov['offline'] == rep['totals']['nodes']
    assert 0 <= ov['coverage']['response_pct'] <= 100 and len(rep['fleet_daily']) == cfg.recent_days + cfg.baseline_days
    assert all(f['action'] for f in rep['findings'] if f['kind'] in ('power', 'availability', 'thermal', 'reboots'))


def test_the_pdf_has_the_same_six_pages(cfg):
    import pytest
    from edge_intelligence import report_pdf
    if not report_pdf.available():
        pytest.skip('WeasyPrint is not installed (the [pdf] extra; the container image has it)')
    from weasyprint import HTML
    html = report_html.render(engine.run(cfg, now=NOW, narrate=False))
    assert report_pdf.render(html)[:5] == b'%PDF-'
    assert len(HTML(string=html).render().pages) == 6                         # nothing spills onto a seventh page


def test_hostile_text_is_escaped(cfg):
    rep = engine.run(cfg, now=NOW, narrate=False)
    rep['narrative'] = '<img src=x onerror=alert(1)> psu first'
    rep['branding'] = {'organisation': '<script>alert(2)</script>'}
    rep['findings'][0]['node_name'] = '"><svg onload=alert(3)>'
    html = report_html.render(rep)
    assert '<img src=x' not in html and '<script>alert' not in html and '<svg onload' not in html
    assert '&lt;img src=x onerror=alert(1)&gt;' in html


def test_standalone_readings_alone_flag_a_weak_supply(tmp_path):
    import sys
    sys.path.insert(0, 'tests')
    from test_ml import END, build
    build(tmp_path)
    cfg = Config(data_dir=str(tmp_path), out_dir=str(tmp_path / 'out'), recent_days=14, baseline_days=56)
    rep = engine.run(cfg, now=END, narrate=False)
    pwr = [f for f in rep['findings'] if f['node_name'] == 'pwr-1' and f['kind'] == 'power']
    assert pwr and pwr[0]['evidence']['under_voltage_minutes_recent'] > 0 and pwr[0]['severity'] == 'critical'


def test_the_served_html_report_allows_no_script(cfg):
    cfg.api_token = 't' * 40
    engine.save(engine.run(cfg, now=NOW, narrate=False), cfg.out_dir)
    srv = cli.make_server(cfg, '127.0.0.1', 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request('http://127.0.0.1:%d/v1/report/latest.html' % srv.server_address[1],
                                     headers={'Authorization': 'Bearer ' + 't' * 40})
        with urllib.request.urlopen(req) as r:
            csp = r.headers['Content-Security-Policy']
            assert r.headers['Content-Type'].startswith('text/html') and b'Fleet Intelligence Report' in r.read()
        assert "default-src 'none'" in csp and 'script-src' not in csp
    finally:
        srv.shutdown()


def _seed_security(out_dir, at):
    import json
    import os
    os.makedirs(out_dir, exist_ok=True)
    rows = [{'at': at, 'finding': {'id': 'f1', 'kind': 'advisory', 'severity': 'critical', 'title': 'web server: <b>CVE-0000-0001</b>',
                                   'evidence': {}, 'source': 'hostguard'},
             'similar': [{'like': 'an unrelated weak case', 'outcome': 'nothing', 'times': 1, 'score': 0.36},
                         {'like': 'web server advisory, image pulled again', 'outcome': 'fixed by a new image', 'times': 2, 'score': 0.8}],
             'recommendation': {'action': 'hold_update', 'why': 'x', 'by': 'rules'}, 'kev': None, 'verdict': 'taken',
             'reason': 'safe action', 'result': 'written'},
            {'at': '2000-01-01T00:00:00Z', 'finding': {'title': 'too old to count'}, 'recommendation': {'action': 'raise_alert'},
             'verdict': 'taken'}]
    with open(os.path.join(out_dir, 'security-audit.jsonl'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(json.dumps(r) for r in rows) + '\nnot json\n')


def test_the_report_shows_the_security_loop_and_like_before(cfg):
    _seed_security(cfg.out_dir, (NOW - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ'))
    rep = engine.run(cfg, now=NOW, narrate=False)
    sec = rep['security']
    assert sec['decisions'] == 1 and sec['verdicts'] == {'taken': 1}          # the old row is outside the period
    rep['findings'][0]['similar'] = [{'score': 0.9, 'template': 'supply too weak on <node>', 'source': 'edgeshell',
                                      'subject': 'x', 'outcome': 'supply replaced', 'at': '2026-11-01', 'cases_like_this': 3}]
    rep['findings'][1]['similar'] = [{'score': 0.40, 'template': 'a weak match', 'source': 'edgeshell', 'subject': 'x',
                                      'outcome': None, 'at': '2026-11-01', 'cases_like_this': 1}]
    html = report_html.render(rep)
    assert 'a weak match' not in html                                          # below the card's bar, not cited
    assert 'an unrelated weak case' not in html                                # a weak precedent in the log is not shown
    assert 'Security this period' in html and 'hold update' in html and 'fixed by a new image' in html
    assert '&lt;b&gt;CVE-0000-0001' in html and '<b>CVE' not in html          # outside text is escaped
    assert 'Like before: supply too weak on &lt;node&gt; (supply replaced)' in html
    md = engine.markdown(rep)
    assert '## Security this period' in md and 'Like before: web server advisory' in md
    assert html.count('class="page"') == 6


def test_no_security_loop_no_section_problem(cfg):
    rep = engine.run(cfg, now=NOW, narrate=False)
    assert rep['security'] is None
    assert 'No security decision in this period' in report_html.render(rep)

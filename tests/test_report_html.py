"""The branded HTML report: complete, escaped, script-free, and served with a strict policy."""
import re
import threading
import urllib.request

from conftest import NOW

from edge_intelligence import cli, engine, report_html
from edge_intelligence.config import Config


def test_the_report_has_every_section_credits_and_no_script(cfg):
    cfg.report = {'organisation': 'Example Utility', 'prepared_for': 'Operations'}
    rep = engine.run(cfg, now=NOW, narrate=False)
    html = report_html.render(rep)
    for part in ('EdgeShell', 'SenseHive', 'MQTT heartbeat agent', 'Layer 1: statistics and ML', 'Layer 2: local language model',
                 'Layer 3: Kev', 'Executive summary', 'Where every number comes from', 'Fleet health', 'Predictions',
                 'The nodes that need attention', 'Connecting the dots', 'Second opinion',
                 'Product life cycle and what can break the data', 'Data you can trust less', 'Method, rules and references',
                 'Example Utility', 'Prepared for Operations', 'Breiman'):
        assert part in html, part
    assert '<script' not in html.lower() and 'javascript:' not in html.lower()
    assert '<svg' in html and 'Act now' in html and 'psu' in html
    assert not re.search(r'(src|href)="http://', html)                       # no external resource loaded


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

"""Build compass_outlook.json: the Outlook panel's data (where growth comes from, public finances, credit, confidence)
from the feed's `extra` block (fetch_compass.py). Long format, one row per country, series and period:
  {country, key, freq, period, value[, forecast]}; each series' label, unit and source are listed in the meta "Series".
Periods are YYYY-MM (quarters by their first month) for monthly and quarterly series, YYYY for annual (IMF, with
forecasts flagged by `forecast` = 1 for years after the last complete one). Monthly and quarterly series start in 2019.
Credit spreads are converted from percentage points to basis points.
Derived here: US fixed investment contribution = gross private domestic investment minus inventories (BEA)."""
import json, os, datetime

FEED = os.environ.get('COMPASS_FEED', 'feed.json')
feed = json.load(open(FEED)) if os.path.exists(FEED) else {}
extra = feed.get('extra', [])
YEAR = datetime.date.today().year
# IMF WEO (Oct 2026): the current year is still an estimate, later years are forecasts
LAST_ACTUAL = YEAR - 1
rows = []
series = {}
by = {e['key']: e for e in extra}


def emit(e, data=None, key=None, label=None):
    data = data if data is not None else e['data']
    for p, v in sorted(data.items()):
        if e['freq'] == 'A':
            if not (2015 <= int(p) <= 2031): continue
        elif p < '2019-01': continue
        k = key or e['key'].split('.', 1)[1]
        bp = k.startswith('spread_')            # credit spreads are shown in basis points
        series[(e['country'], k)] = (label or e['label'], 'bp' if bp else e['unit'], e['freq'], e['source'])
        r = {'country': e['country'], 'key': k, 'freq': e['freq'], 'period': str(p), 'value': round(float(v) * (100 if bp else 1), 3)}
        if e['freq'] == 'A': r['forecast'] = 1 if int(p) > LAST_ACTUAL else 0
        rows.append(r)


for e in extra:
    if e['key'] == 'US.contrib_investment':   # BEA private investment includes inventories: split it
        inv = by.get('US.contrib_inventories', {}).get('data', {})
        fixed = {p: v - inv[p] for p, v in e['data'].items() if p in inv}
        emit(e, fixed, 'contrib_investment', 'Contribution to GDP growth: Fixed private investment (pp, annualised q/q)')
        continue
    emit(e)

# forward gauges (gauges.py, run by the GitHub job): probabilities in %, recession months, track record
GA = os.path.join(os.path.dirname(os.path.abspath(FEED)), 'gauges.json')
gauges = json.load(open(GA)) if os.path.exists(GA) else {}
for cc, g in gauges.get('economies', {}).items():
    for k in ('slow6', 'rec12'):
        series[(cc, 'gauge_' + k)] = (g[k]['target'] + ' - model: ' + g[k]['model'], '%', 'M', 'compass/gauges.py, walk-forward logistic regression')
        for p, v in g[k]['series'].items():
            if p >= '2000-01': rows.append({'country': cc, 'key': 'gauge_' + k, 'freq': 'M', 'period': p, 'value': round(v * 100, 1)})
        for sk, sv in (g[k].get('stats') or {}).items():
            if isinstance(sv, (int, float)): rows.append({'country': cc, 'key': f'gauge_{k}_{sk}', 'freq': 'S', 'period': 'all', 'value': sv})
    for p in g.get('recession_months', []):
        if p >= '2000-01': rows.append({'country': cc, 'key': 'recession', 'freq': 'M', 'period': p, 'value': 1})
json.dump({'rows': rows, 'meta': [{'label': 'build_outlook.py', 'value': open(__file__).read(), 'type': 'code', 'lang': 'python'},
                                  {'label': 'Input', 'value': f"compass/feed.json extra block, generated {feed.get('generated', '?')}; compass/gauges.json, generated {gauges.get('generated', 'not available')}"},
                                  {'label': 'Series', 'value': '\n'.join(f'{c}.{k}: {l} [{u}, {f}] source: {s}' for (c, k), (l, u, f, s) in sorted(series.items()))},
                                  {'label': 'Built', 'value': datetime.date.today().isoformat()}]},
          open('compass_outlook.json', 'w'), separators=(',', ':'))
print('outlook rows', len(rows), 'series', len({(r['country'], r['key']) for r in rows}))

"""Forward gauges for the Economic Cycle Compass (Dec 2026): US, euro area (also shown for Spain), UK, Mexico. Runs in GitHub Actions after fetch_compass.py and writes
compass/gauges.json. Method and choice of models from the research on branch cycle-research (compass/research/cycle_model.py):

- Slowdown gauge: P(activity falls against trend over the next 6 months). Label: the GDP gap to a two-sided HP trend
  (lambda 1600) is lower 6 months later. Model: logistic regression on the OECD composite leading indicator (level - 100
  and 3-month change), every economy.
- Recession gauge: P(a recession starts within 12 months), from months not already in recession. Recession: NBER dates
  for the US; two or more quarters of falling real GDP elsewhere. Model: yield curve (10Y minus 3M and its 6-month
  change) for the US and UK; the leading indicator for the euro area, where the curve failed in the test (QE years,
  2023-24 inversion without a recession).
- Walk-forward: each month's probability comes from a model fitted only on labels known by then (6 or 12 months
  earlier), so the whole history is out of sample. The track record (AUC, hit rate) is computed on that history.
Output per economy: {model texts, series {slow6, rec12: {YYYY-MM: probability}}, recession months, stats}."""
import io, json, os, sys, time, datetime as dt
import numpy as np, pandas as pd, requests
from scipy import sparse
from scipy.sparse.linalg import spsolve
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

UA = {'User-Agent': 'compass-gauges/1.0 (github.com/vsvicentesolares-cmd/markets-heatmap)'}
KEY = os.environ.get('FRED_API_KEY')
HERE = os.path.dirname(os.path.abspath(__file__))
IDX = pd.date_range('1985-01-01', pd.Timestamp(dt.date.today()).to_period('M').to_timestamp() - pd.DateOffset(months=1), freq='MS')
LOG = []


def get(url, params=None, tries=3, timeout=180):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout); r.raise_for_status(); return r
        except Exception:
            if i == tries - 1: raise
            time.sleep(5 * (i + 1))


def mkey(p):
    p = str(p)
    if '-Q' in p: y, q = p.split('-Q'); return pd.Timestamp(f'{y}-{(int(q) - 1) * 3 + 1:02d}-01')
    return pd.Timestamp(p[:7] + '-01')


def fred(sid, how='last'):
    if KEY:
        j = get('https://api.stlouisfed.org/fred/series/observations', {'series_id': sid, 'api_key': KEY, 'file_type': 'json', 'observation_start': '1985-01-01'}).json()
        s = pd.Series({pd.Timestamp(o['date']): float(o['value']) for o in j['observations'] if o['value'] not in ('.', '')})
    else:
        df = pd.read_csv(io.StringIO(get(f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=1985-01-01').text))
        v = pd.to_numeric(df.iloc[:, 1], errors='coerce'); s = pd.Series(v.values, index=pd.to_datetime(df.iloc[:, 0])).dropna()
    s = s.sort_index()
    return s.resample('MS').mean() if how == 'avg' else s.resample('MS').last()


def oecd_cli():
    r = get('https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_CLI,/USA+G4E+GBR+MEX.M.LI......', {'startPeriod': '1985-01', 'format': 'csvfilewithlabels'})
    df = pd.read_csv(io.StringIO(r.text)); df = df[(df['ADJUSTMENT'] == 'AA') & (df['TRANSFORMATION'] == 'IX')]
    return {a: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).sort_index() for a, g in df.groupby('REF_AREA')}


def oecd_finmark(area, measure):
    r = get(f'https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_FINMARK,/{area}.M.{measure}......', {'startPeriod': '1985-01', 'format': 'csvfilewithlabels'})
    df = pd.read_csv(io.StringIO(r.text))
    return pd.Series(df['OBS_VALUE'].values, index=[mkey(p) for p in df['TIME_PERIOD']]).groupby(level=0).last().sort_index()


def eurostat_gdp():
    j = get('https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/namq_10_gdp',
            [('geo', 'EA20'), ('unit', 'CLV10_MEUR'), ('s_adj', 'SCA'), ('na_item', 'B1GQ'), ('sinceTimePeriod', '1995-Q1'), ('format', 'JSON'), ('lang', 'EN')]).json()
    tpos = {v: k for k, v in j['dimension']['time']['category']['index'].items()}
    return pd.Series({mkey(tpos[int(i)]): float(v) for i, v in j['value'].items()}).sort_index()


def ons_gdp():
    j = get('https://www.ons.gov.uk/economy/grossdomesticproductgdp/timeseries/abmi/qna/data').json()
    return pd.Series({pd.Timestamp(f"{o['date'][:4]}-{(int(o['date'][-1]) - 1) * 3 + 1:02d}-01"): float(o['value']) for o in j['quarters'] if o['value']}).sort_index()


def boe_bank_rate():
    url = ('https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/1985'
           '&Dateto=now&SeriesCodes=IUDBEDR&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N')
    df = pd.read_csv(io.StringIO(get(url).text)); d = pd.to_datetime(df.iloc[:, 0], format='%d %b %Y')
    return pd.Series(df.iloc[:, 1].values, index=d).sort_index().resample('MS').last()


def hp(y, lam):
    n = len(y); e = np.ones(n); Dm = sparse.diags([e[:-2], -2 * e[:-2], e[:-2]], [0, 1, 2], shape=(n - 2, n))
    return spsolve((sparse.eye(n) + lam * Dm.T @ Dm).tocsc(), y)


def gap_monthly(q):
    q = q.dropna(); lg = np.log(q.values); g = pd.Series((lg - hp(lg, 1600)) * 100, index=q.index + pd.DateOffset(months=1))
    return g.reindex(IDX.union(g.index)).interpolate(limit_area='inside').reindex(IDX)


def technical(q):
    q = q.dropna(); neg = q.pct_change() < 0; rq = neg & (neg.shift(1, fill_value=False) | neg.shift(-1, fill_value=False))
    m = pd.Series(0.0, index=IDX)
    for t, v in rq.items():
        if v: m[(m.index >= t) & (m.index < t + pd.DateOffset(months=3))] = 1
    m[m.index > q.index[-1] + pd.DateOffset(months=2)] = np.nan; m[m.index < q.index[0]] = np.nan
    return m


def walk(X, y, H, start, C=0.3, min_train=120):
    out = {}
    for t in X.index[X.index >= start]:
        cut = t - pd.DateOffset(months=H); Xtr, ytr = X.loc[:cut], y.loc[:cut]
        ok = Xtr.notna().all(1) & ytr.notna(); Xtr, ytr = Xtr[ok], ytr[ok]; xt = X.loc[[t]]
        if len(ytr) < min_train or xt.isna().any(axis=None) or ytr.nunique() < 2 or ytr.sum() < 3: continue
        mu, sd = Xtr.mean(), Xtr.std().replace(0, 1)
        m = LogisticRegression(C=C, max_iter=3000).fit((Xtr - mu) / sd, ytr)
        out[t] = float(m.predict_proba((xt - mu) / sd)[0, 1])
    return pd.Series(out, dtype=float)


def stats(p, y):
    i = p.index; yy, pp = y.reindex(i), p; ok = yy.notna() & pp.notna(); yy, pp = yy[ok], pp[ok]
    if len(yy) < 24 or yy.nunique() < 2: return None
    return {'auc': round(float(roc_auc_score(yy, pp)), 2), 'hit': round(float(100 * ((pp >= 0.5) == (yy == 1)).mean())), 'n': int(len(yy)),
            'events': round(float(100 * yy.mean())), 'since': str(pp.index[0].date())[:7], 'to': str(pp.index[-1].date())[:7]}


def build():
    cli = oecd_cli()
    def clif(a): c = cli[a].reindex(IDX); return pd.DataFrame({'cli': c - 100, 'cli_ch3': c.diff(3)})
    def curvef(curve): return pd.DataFrame({'curve': curve, 'curve_ch6': curve.diff(6)})
    E = {}
    # United States
    try:
        gdp = fred('GDPC1'); gdp = gdp[gdp.index.month.isin([1, 4, 7, 10])]
        E['US'] = dict(gdp=gdp, rec=fred('USREC').reindex(IDX), slow=clif('USA'), recX=curvef(fred('T10Y3M', 'avg').reindex(IDX)), start='2000-01-01',
                       slow_model='OECD leading indicator (level and 3-month change)', rec_model='Yield curve: 10Y minus 3M Treasury yields (level and 6-month change)',
                       rec_def='NBER recession dates')
    except Exception as e: LOG.append(f'US: {e!r}'[:200])
    # Euro area
    try:
        E['EZ'] = dict(gdp=eurostat_gdp(), rec=None, slow=clif('G4E'), recX=clif('G4E'), start='2006-01-01',
                       slow_model='OECD leading indicator for the four big euro area economies (level and 3-month change)',
                       rec_model='OECD leading indicator (the yield curve failed for the euro area in the 2006-2026 test)', rec_def='two or more quarters of falling real GDP (Eurostat, euro area 20)')
    except Exception as e: LOG.append(f'EZ: {e!r}'[:200])
    # United Kingdom
    try:
        r10 = oecd_finmark('GBR', 'IRLT').reindex(IDX); r3 = oecd_finmark('GBR', 'IR3TIB').reindex(IDX)
        try: r3 = r3.combine_first(boe_bank_rate().reindex(IDX))              # 3M interbank ends Feb 2026: Bank Rate after
        except Exception as e: LOG.append(f'BoE Bank Rate: {e!r}'[:150])
        E['UK'] = dict(gdp=ons_gdp(), rec=None, slow=clif('GBR'), recX=curvef(r10 - r3), start='2000-01-01',
                       slow_model='OECD leading indicator (level and 3-month change)', rec_model='Yield curve: 10Y gilt minus 3M interbank rate (Bank Rate after Feb 2026), level and 6-month change',
                       rec_def='two or more quarters of falling real GDP (ONS)')
    except Exception as e: LOG.append(f'UK: {e!r}'[:200])
    # Mexico
    try:
        gdp = fred('NGDPRSAXDCMXQ'); gdp = gdp[gdp.index.month.isin([1, 4, 7, 10])]
        E['MX'] = dict(gdp=gdp, rec=None, slow=clif('MEX'), recX=clif('MEX'), start='2005-01-01',
                       slow_model='OECD leading indicator for Mexico (level and 3-month change)',
                       rec_model='OECD leading indicator (the US yield curve did not anticipate Mexican recessions in the 2005-2026 test)',
                       rec_def='two or more quarters of falling real GDP (INEGI via FRED)')
    except Exception as e: LOG.append(f'MX: {e!r}'[:200])
    OUT = {'generated': dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), 'method': __doc__, 'economies': {}, 'log': LOG}
    for cc, e in E.items():
        try:
            gap = gap_monthly(e['gdp']); rec = e['rec'] if e['rec'] is not None else technical(e['gdp'])
            y6 = (gap.shift(-6) < gap).astype(float).where(gap.shift(-6).notna() & gap.notna())
            fut = pd.concat([rec.shift(-k) for k in range(1, 13)], axis=1)
            y12 = fut.max(axis=1).where((rec == 0) & fut.notna().all(axis=1))
            p6 = walk(e['slow'], y6, 6, e['start']); p12 = walk(e['recX'], y12, 12, e['start'])
            p12 = p12.where(rec.reindex(p12.index) != 1)                       # no "recession ahead" reading inside a recession
            starts = [str(t.date())[:7] for t in rec.index if rec.get(t) == 1 and rec.get(t - pd.DateOffset(months=1)) == 0]
            OUT['economies'][cc] = {
                'slow6': {'model': e['slow_model'], 'target': 'activity (GDP gap to its trend) lower in 6 months',
                          'series': {str(t.date())[:7]: round(v, 3) for t, v in p6.items()}, 'stats': stats(p6, y6)},
                'rec12': {'model': e['rec_model'], 'target': 'a recession starts within 12 months (' + e['rec_def'] + ')',
                          'series': {str(t.date())[:7]: round(v, 3) for t, v in p12.dropna().items()}, 'stats': stats(p12.dropna(), y12)},
                'recession_months': [str(t.date())[:7] for t, v in rec.items() if v == 1], 'recession_starts': starts}
            LOG.append(f"{cc}: slow6 {OUT['economies'][cc]['slow6']['stats']} rec12 {OUT['economies'][cc]['rec12']['stats']}")
        except Exception as ex: LOG.append(f'{cc} model: {ex!r}'[:200])
    return OUT


if __name__ == '__main__':
    out = build()
    json.dump(out, open(os.path.join(HERE, 'gauges.json'), 'w'), separators=(',', ':'))
    print('\n'.join(out['log']))
